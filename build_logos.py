#!/usr/bin/env python3
"""Build compact dist/channel_logos.json from tv-logo/tv-logos (1 GitHub tree request).

Maps normalized channel names -> relative path under:
  https://cdn.jsdelivr.net/gh/tv-logo/tv-logos@main/countries/<path>
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

TREE_URL = "https://api.github.com/repos/tv-logo/tv-logos/git/trees/main?recursive=1"
OUT_PATH = Path(__file__).parent / "dist" / "channel_logos.json"
REGIONS = ("united-states", "canada", "united-kingdom", "india", "international")
_REGION_SUFFIXES = (
    "-us", "-ca", "-uk", "-in", "-hz", "-logo", "-network", "-channel", "-tv",
    "-hd", "-uhd", "-4k", "-east", "-west", "-white", "-black", "-dark", "-light",
)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def norm_key(raw: str) -> str:
    s = raw.lower().strip()
    s = s.replace("&", " and ").replace("+", " plus ")
    return _NON_ALNUM.sub(" ", s).strip()


def main() -> int:
    req = urllib.request.Request(TREE_URL, headers={"User-Agent": "CorvikEPG/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    tree = data.get("tree") or []
    logos: dict[str, str] = {}
    # Order preference: US -> CA -> UK -> IN -> INTL
    region_rank = {r: i for i, r in enumerate(REGIONS)}
    candidates: list[tuple[int, int, str]] = []

    for node in tree:
        path = str(node.get("path") or "")
        if not path.startswith("countries/") or not path.endswith(".png"):
            continue
        rel = path[len("countries/"):]
        parts = rel.split("/", 1)
        if len(parts) != 2 or parts[0] not in region_rank:
            continue
        # Prefer standard (non-hz/non-dark/non-alt) primary logo variants
        lower = parts[1].lower()
        pen = 0
        if "-hz-" in lower or "-alt" in lower or "-201" in lower or "-200" in lower:
            pen += 2
        if "black" in lower or "dark" in lower:
            pen += 3
        candidates.append((region_rank[parts[0]], pen, rel))

    candidates.sort()
    for _, _, rel in candidates:
        stem = rel.split("/")[-1][:-4].lower()
        keys = {norm_key(stem)}
        trimmed = stem
        for suf in _REGION_SUFFIXES:
            if trimmed.endswith(suf):
                trimmed = trimmed[: -len(suf)]
                keys.add(norm_key(trimmed))
        for suf in _REGION_SUFFIXES:
            if trimmed.endswith(suf):
                trimmed = trimmed[: -len(suf)]
                keys.add(norm_key(trimmed))
        for k in keys:
            if len(k) >= 2 and k not in logos:
                logos[k] = rel

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(logos, separators=(",", ":")), encoding="utf-8")
    kb = OUT_PATH.stat().st_size / 1024
    print(f"Wrote {OUT_PATH} ({kb:.1f} KB, {len(logos)} logo keys)")
    for sample in ("accuweather", "espn", "cnn", "hbo", "fox", "nbc", "cbs", "abc", "bbc one", "star plus"):
        print(f"  {sample!r}: {logos.get(sample)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
