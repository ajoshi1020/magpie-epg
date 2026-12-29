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
REASONS_CACHE_OUT = Path(__file__).parent / "dist" / "rating_reasons_cache.json"
REASONS_CACHE_URL = "https://ajoshi1020.github.io/magpie-epg/rating_reasons_cache.json"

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
    poster = raw.get("poster_path")
    if poster:
        out["p"] = poster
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


def load_rating_reasons_cache() -> dict[str, str]:
    try:
        req = urllib.request.Request(REASONS_CACHE_URL, headers={"User-Agent": "MagpieEPG/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    if REASONS_CACHE_OUT.exists():
        try:
            data = json.loads(REASONS_CACHE_OUT.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def gemini_json(gemini_keys: list[str], prompt: str, timeout: int = 30) -> Any:
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }).encode("utf-8")
    for key in gemini_keys:
        if not key:
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent?key={key}"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception:
            continue
    return None


def tavily_search(tavily_keys: list[str], query: str) -> dict[str, Any] | None:
    for tavily_key in tavily_keys:
        if not tavily_key:
            continue
        body = json.dumps({
            "api_key": tavily_key,
            "query": query,
            "search_depth": "basic",
            "max_results": 4,
            "include_answer": True,
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.tavily.com/search",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None


def normalize_reason_text(raw: str) -> str:
    s = (raw or "").strip().strip('"').strip()
    if not s or s.upper() == "NONE":
        return ""
    if s.lower().startswith("for "):
        s = s[4:].strip()
    return s


def supabase_req(method: str, path: str, payload: Any = None) -> Any:
    supa_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    supa_key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    if not supa_url or not supa_key:
        return None
    headers = {
        "apikey": supa_key,
        "Authorization": f"Bearer {supa_key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{supa_url}/rest/v1/{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else None


def populate_rating_reasons(shelves: list[dict[str, Any]]) -> None:
    gemini_keys = [
        k.strip()
        for k in (os.environ.get("GEMINI_API_KEY", ""), os.environ.get("GEMINI_API_KEY_FALLBACK", ""))
        if k.strip()
    ]
    tavily_keys = [
        k.strip()
        for k in (os.environ.get("TAVILY_API_KEY", ""), os.environ.get("TAVILY_API_KEY_FALLBACK", ""))
        if k.strip()
    ]
    cache = load_rating_reasons_cache()

    # Sync any previously completed Supabase rows into local cache (never re-query!)
    pending_from_supa: list[dict[str, Any]] = []
    try:
        done_rows = supabase_req("GET", "magpie_titles?select=key,rating_reason&status=eq.done&rating_reason=neq.")
        if isinstance(done_rows, list):
            for row in done_rows:
                k = str(row.get("key") or "")
                rr = str(row.get("rating_reason") or "").strip()
                if k and rr and k not in cache:
                    cache[k] = rr
        pend = supabase_req("GET", "magpie_titles?select=key,title,year,is_series&status=eq.pending&limit=60")
        if isinstance(pend, list):
            pending_from_supa = pend
    except Exception as exc:
        print(f"  ! supabase sync skipped: {exc}", file=sys.stderr)

    if not gemini_keys:
        print("GEMINI_API_KEY not set — reusing cached rating reasons only.")
    else:
        # Collect unique movies needing lookup (curated shelves + queued titles sent by TV apps!)
        unique_movies: dict[str, dict[str, Any]] = {}
        for row in pending_from_supa:
            if row.get("is_series"):
                continue
            ck = str(row.get("key") or "")
            t = str(row.get("title") or "").strip()
            y = int(row.get("year") or 0)
            if ck and t and ck not in cache and ck not in unique_movies:
                unique_movies[ck] = {"t": t, "n": normalize_title(t), "y": y, "m": "movie"}
        for shelf in shelves:
            for item in shelf["items"]:
                if item.get("m") != "movie":
                    continue
                ck = f"{item['n']}:{item.get('y', 0)}"
                if ck not in cache and ck not in unique_movies:
                    unique_movies[ck] = item

        # Step 1: 0 Tavily credits — batch catalog movies (<2025) through Gemini
        catalog = [(ck, it) for ck, it in unique_movies.items() if (it.get("y") or 0) and (it.get("y") or 0) < 2025]
        for start in range(0, len(catalog), 25):
            chunk = catalog[start : start + 25]
            lines = "\n".join(f"- {it['t']} ({it.get('y', 0)})" for _, it in chunk)
            prompt = (
                "For each movie below, give the exact official MPAA/MPA rating reason if you are 100% certain "
                '(example: "Rated R for some sexuality, nudity and language."). '
                "If NOT 100% sure, reply NONE. "
                'Reply ONLY as a JSON object mapping "Title (Year)" to the reason string or "NONE".\n'
                + lines
            )
            res = gemini_json(gemini_keys, prompt, timeout=40)
            if isinstance(res, dict):
                for ck, it in chunk:
                    label = f"{it['t']} ({it.get('y', 0)})"
                    reason = normalize_reason_text(str(res.get(label, "")))
                    if reason:
                        cache[ck] = reason

        # Step 2: Live Tavily + Gemini for remaining uncached movies (failover across 2 keys, capped at 85/run)
        if tavily_keys:
            remaining = [(ck, it) for ck, it in unique_movies.items() if ck not in cache]
            looked_up = 0
            for ck, it in remaining[:85]:
                title = it["t"]
                year = it.get("y") or 0
                q = f'"{title}" {year if year else ""} MPAA rating "Rated" for'.strip()
                t_res = tavily_search(tavily_keys, q)
                if not t_res:
                    continue
                snippets = []
                if t_res.get("answer"):
                    snippets.append("ANSWER: " + str(t_res["answer"]))
                for r in (t_res.get("results") or [])[:4]:
                    snippets.append(f"- {r.get('title', '')}: {str(r.get('content', ''))[:350]}")
                if not snippets:
                    continue
                prompt = (
                    f'Based ONLY on these live web search snippets for "{title}" ({year}), '
                    'extract the official MPAA/MPA rating reason sentence (example: "Rated R for language."). '
                    'If no official reason is stated in the snippets, reply NONE. '
                    'Reply ONLY as JSON: {"reason": "..." or "NONE"}\n\n'
                    + "\n".join(snippets)
                )
                g_res = gemini_json(gemini_keys, prompt, timeout=25)
                reason = normalize_reason_text(str((g_res or {}).get("reason", "")))
                cache[ck] = reason  # cache both hits and "" so we don't burn credits re-querying
                looked_up += 1
                time.sleep(0.15)
            print(f"  ✓ Rating reasons: looked up {looked_up} via Tavily+Gemini (cache size: {len(cache)})")

    # Upsert completed rows back to Supabase (pending queue -> done + keep permanent DB in sync!)
    try:
        upsert_rows = []
        seen_keys: set[str] = set()
        for row in pending_from_supa:
            ck = str(row.get("key") or "")
            if ck in cache and ck not in seen_keys:
                seen_keys.add(ck)
                upsert_rows.append({
                    "key": ck,
                    "title": str(row.get("title") or ""),
                    "year": int(row.get("year") or 0),
                    "is_series": bool(row.get("is_series")),
                    "rating_reason": cache[ck],
                    "status": "done",
                })
        for ck, rr in cache.items():
            if not rr or ck in seen_keys or ":" not in ck:
                continue
            norm_part, yr_part = ck.rsplit(":", 1)
            yr_val = int(yr_part) if yr_part.isdigit() else 0
            seen_keys.add(ck)
            upsert_rows.append({
                "key": ck,
                "title": norm_part,
                "year": yr_val,
                "is_series": False,
                "rating_reason": rr,
                "status": "done",
            })
        for start in range(0, len(upsert_rows), 100):
            supabase_req("POST", "magpie_titles", upsert_rows[start : start + 100])
        if upsert_rows:
            print(f"  ✓ Synced {len(upsert_rows)} rating reason rows to Supabase")
    except Exception as exc:
        print(f"  ! supabase upsert skipped: {exc}", file=sys.stderr)

    # Attach cached rating reasons to all matching movie items
    attached = 0
    for shelf in shelves:
        for item in shelf["items"]:
            if item.get("m") != "movie":
                continue
            ck = f"{item['n']}:{item.get('y', 0)}"
            reason = cache.get(ck, "")
            if reason:
                item["rr"] = reason
                attached += 1
    print(f"  ✓ Attached official MPAA reasons to {attached} shelf entries")

    REASONS_CACHE_OUT.parent.mkdir(parents=True, exist_ok=True)
    REASONS_CACHE_OUT.write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")


def sync_tmdb_meta_to_supabase(api_key: str, shelves: list[dict[str, Any]]) -> None:
    """Persist full TMDB metadata for curated shelf items (0 extra calls) and
    backfill existing magpie_titles rows where tmdb_meta is still NULL."""
    supa_url = os.environ.get("SUPABASE_URL", "").strip()
    supa_key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    if not supa_url or not supa_key:
        return

    # 1. Upsert enriched items from curated shelves (0 extra TMDB calls!)
    curated_by_key: dict[str, dict[str, Any]] = {}
    for shelf in shelves:
        for item in shelf["items"]:
            if not (item.get("ov") or item.get("cert") or item.get("cast") or item.get("rt") or item.get("sc")):
                continue
            ck = f"{item['n']}:{item.get('y', 0)}"
            if ck not in curated_by_key:
                meta = {k: v for k, v in item.items() if k != "rr"}
                curated_by_key[ck] = meta

    # 2. Check which existing Supabase rows still have tmdb_meta = NULL
    null_rows = supabase_req(
        "GET",
        "magpie_titles?tmdb_meta=is.null&select=key,title,year,is_series,rating_reason&limit=250",
    ) or []

    upsert_rows: list[dict[str, Any]] = []
    backfilled = 0
    reused = 0
    for row in null_rows:
        ck = str(row.get("key") or "")
        if not ck:
            continue
        meta = curated_by_key.get(ck)
        if meta:
            reused += 1
        elif backfilled < 200:
            raw_title = str(row.get("title") or "").strip()
            year = int(row.get("year") or 0)
            is_series = bool(row.get("is_series"))
            if not raw_title:
                continue
            mtype = "tv" if is_series else "movie"
            q: dict[str, Any] = {"query": raw_title, "include_adult": "false"}
            if 1900 < year < 2100:
                q["first_air_date_year" if is_series else "year"] = year
            try:
                sr = tmdb_get(api_key, f"/search/{mtype}", q)
                results = sr.get("results") or []
                if not results:
                    continue
                built = convert_item(results[0], mtype)
                if not built:
                    continue
                enrich_item(api_key, built)
                meta = built
                backfilled += 1
            except Exception as exc:
                print(f"  ! tmdb backfill failed for {ck}: {exc}", file=sys.stderr)
                continue
        if meta:
            upsert_rows.append({
                "key": ck,
                "title": str(meta.get("t") or row.get("title") or ""),
                "year": int(meta.get("y") or row.get("year") or 0),
                "is_series": bool(row.get("is_series") or meta.get("m") == "tv"),
                "tmdb_meta": meta,
                "rating_reason": str(row.get("rating_reason") or ""),
                "status": "done" if (row.get("rating_reason") or meta.get("m") == "tv") else "pending",
            })

    # Also seed any curated shelf items not yet in Supabase
    seen_null_keys = {str(r.get("key") or "") for r in null_rows}
    for ck, meta in curated_by_key.items():
        if ck in seen_null_keys:
            continue
        row_obj: dict[str, Any] = {
            "key": ck,
            "title": str(meta.get("t") or ""),
            "year": int(meta.get("y") or 0),
            "is_series": meta.get("m") == "tv",
            "tmdb_meta": meta,
        }
        upsert_rows.append(row_obj)

    with_rr = [r for r in upsert_rows if "rating_reason" in r]
    without_rr = [r for r in upsert_rows if "rating_reason" not in r]
    for start in range(0, len(with_rr), 100):
        supabase_req("POST", "magpie_titles?on_conflict=key", with_rr[start : start + 100])
    for start in range(0, len(without_rr), 100):
        supabase_req("POST", "magpie_titles?on_conflict=key", without_rr[start : start + 100])
    print(f"  ✓ Supabase tmdb_meta sync: {reused} reused from shelves, {backfilled} backfilled from TMDB, {len(upsert_rows)} total upserted")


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

    try:
        populate_rating_reasons(payload["shelves"])
    except Exception as exc:
        print(f"  ! rating reasons step skipped: {exc}", file=sys.stderr)

    try:
        sync_tmdb_meta_to_supabase(api_key, payload["shelves"])
    except Exception as exc:
        print(f"  ! supabase tmdb_meta sync skipped: {exc}", file=sys.stderr)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    size_kb = OUT_PATH.stat().st_size / 1024
    print(f"Wrote {OUT_PATH} ({size_kb:.1f} KB, {len(payload['shelves'])} shelves)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
