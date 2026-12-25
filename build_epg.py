#!/usr/bin/env python3
"""
magpie-epg builder:
Downloads public XMLTV feeds from epgshare01.online, trims old/far-future programs,
computes region-preserving normalized lookup keys (+ FCC call signs for US locals),
and emits ultra-compact per-region .json.gz bundles + manifest.json for GitHub Pages.

Zero third-party dependencies (Python stdlib only). Zero IPTV credentials.
"""
import gzip
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

BASE_URL = "https://epgshare01.online/epgshare01/"
OUT_DIR = os.environ.get("EPG_OUT_DIR", "dist")
CACHE_DIR = os.environ.get("EPG_CACHE_DIR", "raw_feeds")
WINDOW_PAST_SEC = 2 * 3600       # keep 2h back so current/recent shows stay populated
WINDOW_FUTURE_SEC = 18 * 3600    # keep 18h ahead (fast <1s TV load, 4x smaller!)
MAX_DESC_LEN = 1000              # full untruncated descriptions

BUNDLES = {
    "us": [("epg_ripper_US2.xml.gz", "US"), ("epg_ripper_US_SPORTS1.xml.gz", "US")],
    "ca": [("epg_ripper_CA2.xml.gz", "CA")],
    "uk": [("epg_ripper_UK1.xml.gz", "UK")],
    "in": [("epg_ripper_IN1.xml.gz", "IN"), ("epg_ripper_IN4.xml.gz", "IN")],
    "extra": [("epg_ripper_AU1.xml.gz", "AU"), ("epg_ripper_MY1.xml.gz", "MY")],
}

COUNTRY_PREFIX_RE = re.compile(r"^(us|usa|ca|can|uk|gb|in|ind|au|my)\s*[:|\-]\s*", re.I)
EVENT_SUFFIX_RE = re.compile(r"\s*-\s*(live|no events?|backup|replay|off air)\s*$", re.I)
REGION_TAG_RE = re.compile(
    r"[\[\(]\s*(east|west|pacific|pst|est|eastern|western|central|mountain|atlantic)\s*[\]\)]",
    re.I,
)
TAG_RE = re.compile(r"[\[\(][^\]\)]*[\]\)]")
NOISE_RE = re.compile(
    r"\b(hd|fhd|uhd|4k|8k|sd|hevc|h265|raw|vip|backup|bkp|alt|feed|tv|ch|channel|now|network|plus1|the)\b",
    re.I,
)
XMLTV_TS_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\s*([+-]\d{4}|Z)?")


def parse_xmltv_ts(raw: str) -> int:
    m = XMLTV_TS_RE.match(raw.strip())
    if not m:
        return 0
    yr, mo, dy, hr, mi, sc = (int(m.group(i)) for i in range(1, 7))
    tz_str = m.group(7) or "+0000"
    if tz_str == "Z":
        offset_sec = 0
    else:
        sign = 1 if tz_str[0] == "+" else -1
        offset_sec = sign * (int(tz_str[1:3]) * 3600 + int(tz_str[3:5]) * 60)
    dt = datetime(yr, mo, dy, hr, mi, sc, tzinfo=timezone.utc)
    return int(dt.timestamp()) - offset_sec


def normalize_key(name: str) -> str:
    s = name.strip()
    s = EVENT_SUFFIX_RE.sub("", s)
    s = COUNTRY_PREFIX_RE.sub("", s)
    s = REGION_TAG_RE.sub(lambda m: f" {m.group(1)} ", s)
    s = TAG_RE.sub(" ", s)
    s = s.replace("&", " and ").replace("+", " and ").replace("!", "")
    s = re.sub(r"[^a-zA-Z0-9]+", " ", s).lower()
    s = re.sub(r"\b(pacific|pst|western)\b", "west", s)
    s = re.sub(r"\b(est|eastern)\b", "east", s)
    s = re.sub(r"\bheros\b", "heroes", s)
    s = re.sub(r"\bextra\b", "xtra", s)
    s = NOISE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\bhbo\s+2\b", "hbo2", s)
    return s


def download_feed(fname: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, fname)
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        return path
    url = BASE_URL + fname
    req = urllib.request.Request(url, headers={"User-Agent": "magpie-epg/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(path, "wb") as out:
        out.write(resp.read())
    return path


def process_feed(path: str, now_ts: int):
    min_ts = now_ts - WINDOW_PAST_SEC
    max_ts = now_ts + WINDOW_FUTURE_SEC
    channels = {}  # id -> {"id": cid, "n": [names], "k": [keys], "p": []}

    with gzip.open(path, "rb") as gz:
        for _, elem in ET.iterparse(gz, events=("end",)):
            if elem.tag == "channel":
                cid = elem.attrib.get("id", "").strip()
                if cid:
                    names = []
                    keys = []
                    seen_k = set()
                    for dn in elem.findall("display-name"):
                        if dn.text and dn.text.strip():
                            t = dn.text.strip()
                            if t not in names:
                                names.append(t)
                            nk = normalize_key(t)
                            if nk and nk not in seen_k:
                                seen_k.add(nk)
                                keys.append(nk)
                    if names:
                        channels[cid] = {"id": cid, "n": names[:3], "k": keys[:4], "p": []}
                elem.clear()
            elif elem.tag == "programme":
                cid = elem.attrib.get("channel", "").strip()
                ch = channels.get(cid)
                if ch is not None:
                    start = parse_xmltv_ts(elem.attrib.get("start", ""))
                    stop = parse_xmltv_ts(elem.attrib.get("stop", ""))
                    if stop > min_ts and start < max_ts and stop > start:
                        title_el = elem.find("title")
                        title = (title_el.text or "").strip() if title_el is not None else ""
                        if title:
                            desc_el = elem.find("desc")
                            desc = (desc_el.text or "").strip().replace("\n", " ") if desc_el is not None else ""
                            if len(desc) > MAX_DESC_LEN:
                                desc = desc[: MAX_DESC_LEN - 1].rstrip() + "…"
                            ch["p"].append([start, stop, title, desc])
                elem.clear()

    # Keep only channels that actually have upcoming/current programs
    out = []
    prog_total = 0
    for ch in channels.values():
        if ch["p"]:
            ch["p"].sort(key=lambda x: x[0])
            prog_total += len(ch["p"])
            out.append(ch)
    return out, prog_total


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    now_ts = int(time.time())
    manifest = {
        "version": 1,
        "updatedAt": now_ts,
        "updatedIso": datetime.now(timezone.utc).isoformat(),
        "bundles": {},
    }

    for bundle_name, feed_list in BUNDLES.items():
        merged = {}
        total_progs = 0
        for fname, _reg in feed_list:
            try:
                path = download_feed(fname)
                chs, p_cnt = process_feed(path, now_ts)
                for c in chs:
                    merged[c["id"]] = c
                total_progs += p_cnt
                print(f"  [{bundle_name}] {fname}: {len(chs)} active channels, {p_cnt} programs")
            except Exception as e:
                print(f"  [{bundle_name}] WARNING failed {fname}: {e}")

        payload = {
            "v": 1,
            "b": bundle_name,
            "u": now_ts,
            "c": list(merged.values()),
        }
        out_path = os.path.join(OUT_DIR, f"{bundle_name}.json.gz")
        raw_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        with gzip.open(out_path, "wb", compresslevel=9) as gz:
            gz.write(raw_bytes)
        gz_size = os.path.getsize(out_path)
        manifest["bundles"][bundle_name] = {
            "file": f"{bundle_name}.json.gz",
            "channels": len(merged),
            "programs": total_progs,
            "bytes": gz_size,
        }
        print(f"=> {bundle_name}.json.gz: {len(merged)} ch, {total_progs} progs, {gz_size/1024:.1f} KB")

    with open(os.path.join(OUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    # Minimal status page at root
    rows = "".join(
        f"<tr><td><code>{k}</code></td><td>{v['channels']}</td><td>{v['programs']}</td><td>{v['bytes']/1024:.1f} KB</td></tr>"
        for k, v in manifest["bundles"].items()
    )
    html = f"""<!doctype html><html><head><meta charset="utf-8"><title>magpie-epg</title>
<style>body{{font-family:system-ui;background:#0b0d12;color:#e5e7eb;padding:32px;max-width:680px;margin:auto}}
table{{width:100%;border-collapse:collapse;margin-top:16px}}td,th{{padding:8px 12px;border-bottom:1px solid #1f2937;text-align:left}}
code{{color:#38bdf8}}</style></head><body>
<h1>magpie-epg</h1><p>Last updated: <code>{manifest['updatedIso']}</code></p>
<p><a style="color:#38bdf8" href="manifest.json">manifest.json</a></p>
<table><tr><th>Bundle</th><th>Channels</th><th>Programs</th><th>Size</th></tr>{rows}</table>
</body></html>"""
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    print("Done! Manifest written to", os.path.join(OUT_DIR, "manifest.json"))


if __name__ == "__main__":
    main()
