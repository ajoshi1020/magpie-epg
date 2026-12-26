#!/usr/bin/env python3
"""Build compact daily curated & enriched VOD shelves from TMDB for Magpie TV.

Reads TMDB_API_KEY from environment (never hardcoded) and writes
dist/vod_curated.json (~180-300 KB). Safe to run on GitHub Actions every 12h.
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

# Map TMDB keyword substrings to clean Netflix-style content advisory tags
_ADVISORY_MAP: list[tuple[tuple[str, ...], str]] = [
    (("gore", "graphic violence", "splatter", "torture", "decapitation", "brutality"), "Gore / Graphic Violence"),
    (("violence", "fight", "murder", "shootout", "assassin", "gunfight", "martial arts", "massacre", "war", "battle"), "Violence"),
    (("profanity", "strong language", "foul language", "curse"), "Language"),
    (("nudity", "sex", "erotic", "sexual", "sensual", "affair"), "Sexual Content / Nudity"),
    (("drug", "cocaine", "heroin", "marijuana", "substance", "addiction", "cartel"), "Substance Use"),
    (("alcohol", "drinking", "drunk", "bar fight"), "Alcohol"),
    (("horror", "demon", "ghost", "haunted", "slasher", "zombie", "monster", "supernatural", "occult"), "Frightening Scenes"),
    (("self harm", "suicide", "depression", "mental illness"), "Mature Themes"),
    (("smoking", "cigarette", "tobacco"), "Smoking"),
]

_GENRE_NAMES: dict[int, str] = {
    28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
    99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
    27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance", 878: "Sci-Fi",
    10770: "TV Movie", 53: "Thriller", 10752: "War", 37: "Western",
    10759: "Action & Adventure", 10762: "Kids", 10763: "News", 10764: "Reality",
    10765: "Sci-Fi & Fantasy", 10766: "Soap", 10767: "Talk", 10768: "War & Politics",
}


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
            time.sleep(0.08)
            return data
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5 * (attempt + 1))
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
    votes = raw.get("vote_count") or 0
    genre_ids = raw.get("genre_ids") or []
    genres = [_GENRE_NAMES[g] for g in genre_ids if g in _GENRE_NAMES][:3]
    out: dict[str, Any] = {
        "id": int(raw.get("id") or 0),
        "t": title,
        "n": norm,
        "y": parse_year(date_field),
        "m": media_type,
        "r": round(float(rating), 1),
        "vc": int(votes),
    }
    if genres:
        out["g"] = genres
    bd = raw.get("backdrop_path")
    if bd:
        out["bd"] = bd
    return out


def extract_cert(detail: dict[str, Any], media_type: str) -> str:
    if media_type == "movie":
        results = (detail.get("release_dates") or {}).get("results") or []
        for country in ("US", "IN", "GB", "CA"):
            for entry in results:
                if entry.get("iso_3166_1") == country:
                    for rel in entry.get("release_dates") or []:
                        cert = (rel.get("certification") or "").strip()
                        if cert:
                            return cert
    else:
        results = (detail.get("content_ratings") or {}).get("results") or []
        for country in ("US", "IN", "GB", "CA"):
            for entry in results:
                if entry.get("iso_3166_1") == country:
                    cert = (entry.get("rating") or "").strip()
                    if cert:
                        return cert
    return ""


def extract_advisories(detail: dict[str, Any], cert: str) -> list[str]:
    kw_block = detail.get("keywords") or {}
    kw_list = kw_block.get("keywords") or kw_block.get("results") or []
    blob = " ".join((k.get("name") or "").lower() for k in kw_list)
    tags: list[str] = []
    for needles, label in _ADVISORY_MAP:
        if any(n in blob for n in needles):
            tags.append(label)
        if len(tags) >= 4:
            break
    if not tags and cert.upper() in ("R", "TV-MA", "NC-17", "A"):
        tags.append("Mature Themes")
    return tags


def extract_trailer(detail: dict[str, Any]) -> str:
    vids = (detail.get("videos") or {}).get("results") or []
    best = ""
    for v in vids:
        if v.get("site") != "YouTube":
            continue
        key = (v.get("key") or "").strip()
        if not key:
            continue
        if v.get("type") == "Trailer" and v.get("official"):
            return key
        if v.get("type") == "Trailer" and not best:
            best = key
        elif not best:
            best = key
    return best


def enrich_item(api_key: str, item: dict[str, Any]) -> None:
    tid = item.get("id") or 0
    if not tid:
        return
    m = item["m"]
    append = "release_dates,credits,videos,keywords,similar" if m == "movie" else "content_ratings,credits,videos,keywords,similar"
    try:
        d = tmdb_get(api_key, f"/{m}/{tid}", {"append_to_response": append})
    except Exception:
        return

    cert = extract_cert(d, m)
    if cert:
        item["cert"] = cert
    tagline = (d.get("tagline") or "").strip()
    if tagline:
        item["tag"] = tagline
    if m == "movie":
        rt = int(d.get("runtime") or 0)
        if rt > 0:
            item["rt"] = rt
    else:
        sc = int(d.get("number_of_seasons") or 0)
        if sc > 0:
            item["sc"] = sc
    ov = (d.get("overview") or "").strip()
    if ov:
        item["ov"] = ov[:500]
    if d.get("backdrop_path"):
        item["bd"] = d["backdrop_path"]
    if d.get("vote_average"):
        item["r"] = round(float(d["vote_average"]), 1)
    if d.get("vote_count"):
        item["vc"] = int(d["vote_count"])
    genres = [g.get("name") for g in (d.get("genres") or []) if g.get("name")][:4]
    if genres:
        item["g"] = genres

    credits = d.get("credits") or {}
    cast = [c.get("name") for c in (credits.get("cast") or [])[:4] if c.get("name")]
    if cast:
        item["cast"] = cast
    directors = [c.get("name") for c in (credits.get("crew") or []) if c.get("job") in ("Director", "Series Director") and c.get("name")]
    if directors:
        item["dir"] = directors[0]
    elif m == "tv":
        creators = [c.get("name") for c in (d.get("created_by") or []) if c.get("name")]
        if creators:
            item["dir"] = creators[0]

    trailer = extract_trailer(d)
    if trailer:
        item["tr"] = trailer
    adv = extract_advisories(d, cert)
    if adv:
        item["adv"] = adv
    sim_raw = (d.get("similar") or {}).get("results") or []
    sim_norms = []
    for s in sim_raw[:12]:
        nm = normalize_title((s.get("title") if m == "movie" else s.get("name")) or "")
        if nm and nm not in sim_norms:
            sim_norms.append(nm)
    if sim_norms:
        item["sim"] = sim_norms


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
            {"with_keywords": "207317|65", "sort_by": "popularity.desc", "vote_count.gte": 40, "include_adult": "false"},
            pages=3, limit=45,
        )
    elif month == 10:
        shelf_id, title = "seasonal", "Halloween & Spooky"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {"with_genres": "27", "sort_by": "popularity.desc", "vote_count.gte": 100, "include_adult": "false"},
            pages=3, limit=45,
        )
    elif month == 2:
        shelf_id, title = "seasonal", "Date Night & Romance"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {"with_genres": "10749", "sort_by": "popularity.desc", "vote_count.gte": 150, "include_adult": "false"},
            pages=3, limit=45,
        )
    elif month in (6, 7, 8):
        shelf_id, title = "seasonal", "Summer Blockbusters"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {"with_genres": "28|12", "sort_by": "revenue.desc", "vote_count.gte": 500, "include_adult": "false"},
            pages=3, limit=45,
        )
    else:
        shelf_id, title = "seasonal", "Critically Acclaimed"
        items = fetch_pages(
            api_key,
            "/discover/movie",
            "movie",
            {"sort_by": "vote_average.desc", "vote_count.gte": 2000, "include_adult": "false"},
            pages=3, limit=45,
        )
    return {"id": shelf_id, "title": title, "items": items}


def build_shelves(api_key: str) -> dict[str, Any]:
    today = dt.datetime.now(dt.timezone.utc).date()
    en_since = (today - dt.timedelta(days=450)).isoformat()
    hi_since = (today - dt.timedelta(days=730)).isoformat()
    today_str = today.isoformat()

    specs: list[tuple[str, str, Any]] = [
        ("en_new_releases", "English New Releases", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_original_language": "en", "primary_release_date.gte": en_since, "primary_release_date.lte": today_str, "sort_by": "popularity.desc", "include_adult": "false"},
            pages=4, limit=70,
        )),
        ("hi_new_releases", "Hindi New Releases", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_original_language": "hi", "primary_release_date.gte": hi_since, "primary_release_date.lte": today_str, "sort_by": "popularity.desc", "include_adult": "false"},
            pages=4, limit=70,
        )),
        ("trending_movies", "Trending Movies", lambda: fetch_pages(api_key, "/trending/movie/week", "movie", pages=3, limit=50)),
        ("trending_tv", "Trending TV Shows", lambda: fetch_pages(api_key, "/trending/tv/week", "tv", pages=3, limit=50)),
        ("seasonal", "Seasonal", lambda: seasonal_shelf(api_key, today)),
        ("action", "Action & Adventure", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_genres": "28", "sort_by": "popularity.desc", "vote_count.gte": 150, "include_adult": "false"},
            pages=3, limit=50,
        )),
        ("comedy", "Comedy", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_genres": "35", "sort_by": "popularity.desc", "vote_count.gte": 150, "include_adult": "false"},
            pages=3, limit=50,
        )),
        ("family", "Family & Animation", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_genres": "10751|16", "sort_by": "popularity.desc", "vote_count.gte": 120, "include_adult": "false"},
            pages=3, limit=50,
        )),
        ("scifi_thriller", "Sci-Fi & Thriller", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_genres": "878|53", "sort_by": "popularity.desc", "vote_count.gte": 150, "include_adult": "false"},
            pages=3, limit=50,
        )),
        ("drama", "Drama", lambda: fetch_pages(
            api_key, "/discover/movie", "movie",
            {"with_genres": "18", "sort_by": "popularity.desc", "vote_count.gte": 150, "include_adult": "false"},
            pages=3, limit=50,
        )),
    ]

    shelves: list[dict[str, Any]] = []
    # Enrich top 20 items of each unique ID (keeps total runtime ~45s and output tiny!)
    enriched_cache: dict[tuple[str, int], dict[str, Any]] = {}
    for shelf_id, label, fn in specs:
        try:
            result = fn()
            shelf = result if isinstance(result, dict) else {"id": shelf_id, "title": label, "items": result}
            for item in shelf["items"][:22]:
                ckey = (item["m"], item.get("id", 0))
                if ckey in enriched_cache:
                    item.update(enriched_cache[ckey])
                else:
                    enrich_item(api_key, item)
                    enriched_cache[ckey] = {k: v for k, v in item.items() if k in ("cert", "tag", "rt", "sc", "ov", "bd", "r", "vc", "g", "cast", "dir", "tr", "adv", "sim")}
            shelves.append(shelf)
            print(f"  ✓ {shelf['id']} ({shelf['title']}): {len(shelf['items'])} items")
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

    print("Building enriched curated VOD shelves from TMDB...")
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
