#!/usr/bin/env python3
"""Build compact daily curated VOD shelves from TMDB for Magpie TV.

Reads TMDB_API_KEY from environment (never hardcoded) and writes
dist/vod_curated.json (~50-90 KB). Safe to run on GitHub Actions every 12h.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TMDB_BASE = "https://api.themoviedb.org/3"
OUT_PATH = Path(__file__).parent / "dist" / "vod_curated.json"

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_title(raw: str) -> str:
    s = raw.lower().strip()
    s = s.replace("&", " and ")
    s = _NON_ALNUM.sub(" ", s).strip()
    return s


def tmdb_get(api_key: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    q = dict(params or {})
    q["api_key"] = api_key
    url = f"{TMDB_BASE}{path}?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "MagpieEPG/1.0", "Accept": "application/json"},
    )
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            time.sleep(0.15)
            return data
        except Exception as exc:
            last_exc = exc
            time.sleep(0.6 * (attempt + 1))
    raise last_exc if last_exc else RuntimeError(f"Failed TMDB request: {path}")


def parse_year(date_str: str | None) -> int:
    if not date_str or len(date_str) < 4:
        return 0
    try:
        return int(date_str[:4])
    except ValueError:
        return 0


def convert_item(raw: dict[str, Any], media_type: str) -> dict[str, Any] | None:
    title = (raw.get("title") if media_type == "movie" else raw.get("name")) or ""
    title = title.strip()
    if not title:
        return None
    norm = normalize_title(title)
    if not norm:
        return None
    date_field = raw.get("release_date") if media_type == "movie" else raw.get("first_air_date")
    rating = raw.get("vote_average") or 0.0
    return {
        "t": title,
        "n": norm,
        "y": parse_year(date_field),
        "m": media_type,
        "r": round(float(rating), 1),
    }


def fetch_pages(
    api_key: str,
    path: str,
    media_type: str,
    params: dict[str, Any] | None = None,
    pages: int = 3,
    limit: int = 60,
) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        p = dict(params or {})
        p["page"] = page
        data = tmdb_get(api_key, path, p)
        results = data.get("results") or []
        if not results:
            break
        for raw in results:
            item = convert_item(raw, media_type)
            if not item:
                continue
            key = (item["n"], item["m"])
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
            if len(out) >= limit:
                return out
    return out


def seasonal_shelf(api_key: str, today: dt.date) -> dict[str, Any]:
    month = today.month
    if month in (11, 12):
        shelf_id, title = "seasonal", "Holiday & Christmas"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {
                "with_keywords": "207317|65",
                "sort_by": "popularity.desc",
                "vote_count.gte": 40,
                "include_adult": "false",
            },
            pages=3,
            limit=50,
        )
    elif month == 10:
        shelf_id, title = "seasonal", "Halloween & Spooky"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {
                "with_genres": "27",
                "sort_by": "popularity.desc",
                "vote_count.gte": 100,
                "include_adult": "false",
            },
            pages=3,
            limit=50,
        )
    elif month == 2:
        shelf_id, title = "seasonal", "Date Night & Romance"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {
                "with_genres": "10749",
                "sort_by": "popularity.desc",
                "vote_count.gte": 150,
                "include_adult": "false",
            },
            pages=3,
            limit=50,
        )
    elif month in (6, 7, 8):
        shelf_id, title = "seasonal", "Summer Blockbusters"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {
                "with_genres": "28|12",
                "sort_by": "revenue.desc",
                "vote_count.gte": 500,
                "include_adult": "false",
            },
            pages=3,
            limit=50,
        )
    else:
        shelf_id, title = "seasonal", "Critically Acclaimed"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {
                "sort_by": "vote_average.desc",
                "vote_count.gte": 2000,
                "include_adult": "false",
            },
            pages=3,
            limit=50,
        )
    return {"id": shelf_id, "title": title, "items": items}


def build_shelves(api_key: str) -> dict[str, Any]:
    today = dt.datetime.now(dt.timezone.utc).date()
    en_since = (today - dt.timedelta(days=450)).isoformat()
    hi_since = (today - dt.timedelta(days=730)).isoformat()
    today_str = today.isoformat()

    specs: list[tuple[str, str, Any]] = [
        (
            "en_new_releases",
            "English New Releases",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_original_language": "en",
                    "primary_release_date.gte": en_since,
                    "primary_release_date.lte": today_str,
                    "sort_by": "popularity.desc",
                    "include_adult": "false",
                },
                pages=4,
                limit=80,
            ),
        ),
        (
            "hi_new_releases",
            "Hindi New Releases",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_original_language": "hi",
                    "primary_release_date.gte": hi_since,
                    "primary_release_date.lte": today_str,
                    "sort_by": "popularity.desc",
                    "include_adult": "false",
                },
                pages=4,
                limit=80,
            ),
        ),
        (
            "trending_movies",
            "Trending Movies",
            lambda: fetch_pages(api_key, "/trending/movie/week", "movie", pages=3, limit=60),
        ),
        (
            "trending_tv",
            "Trending TV Shows",
            lambda: fetch_pages(api_key, "/trending/tv/week", "tv", pages=3, limit=60),
        ),
        (
            "seasonal",
            "Seasonal",
            lambda: seasonal_shelf(api_key, today),
        ),
        (
            "action",
            "Action & Adventure",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_genres": "28",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 150,
                    "include_adult": "false",
                },
                pages=3,
                limit=60,
            ),
        ),
        (
            "comedy",
            "Comedy",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_genres": "35",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 150,
                    "include_adult": "false",
                },
                pages=3,
                limit=60,
            ),
        ),
        (
            "family",
            "Family & Animation",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_genres": "10751|16",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 120,
                    "include_adult": "false",
                },
                pages=3,
                limit=60,
            ),
        ),
        (
            "scifi_thriller",
            "Sci-Fi & Thriller",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_genres": "878|53",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 150,
                    "include_adult": "false",
                },
                pages=3,
                limit=60,
            ),
        ),
        (
            "drama",
            "Drama",
            lambda: fetch_pages(
                api_key,
                "/discover/movie",
                "movie",
                {
                    "with_genres": "18",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 150,
                    "include_adult": "false",
                },
                pages=3,
                limit=60,
            ),
        ),
    ]

    shelves: list[dict[str, Any]] = []
    for shelf_id, label, fn in specs:
        try:
            result = fn()
            if isinstance(result, dict):
                shelves.append(result)
                print(f"  ✓ {result['id']} ({result['title']}): {len(result['items'])} items")
            else:
                shelves.append({"id": shelf_id, "title": label, "items": result})
                print(f"  ✓ {shelf_id} ({label}): {len(result)} items")
        except Exception as exc:
            print(f"  ! skipped {shelf_id}: {exc}", file=sys.stderr)

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "shelves": shelves,
    }


def main() -> int:
    api_key = os.environ.get("TMDB_API_KEY", "").strip()
    if not api_key:
        print("TMDB_API_KEY not set — skipping vod_curated.json build.", file=sys.stderr)
        return 0

    print("Building curated VOD shelves from TMDB...")
    payload = build_shelves(api_key)
    if not payload["shelves"]:
        print("No shelves built — failing.", file=sys.stderr)
        return 1

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    size_kb = OUT_PATH.stat().st_size / 1024
    print(f"Wrote {OUT_PATH} ({size_kb:.1f} KB, {len(payload['shelves'])} shelves)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
