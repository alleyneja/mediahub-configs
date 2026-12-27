#!/usr/bin/env python3
"""Set One Pace season titles (arc names) and summaries in Plex.

Data comes from onepace.net (arc name + description), saved in data/one-pace-seasons.json.
Plex keeps this in its own database, so re-run after a library rebuild.
Usage (on r9, where Plex is local):  PLEX_TOKEN=... python3 one-pace-plex-seasons.py [--only N] [--dry-run]
Env: PLEX_URL (default http://localhost:32400), PLEX_SECTION (default 2 = TV), PLEX_SHOW (default: look up "One Pace").
"""
import json, os, sys, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

URL = os.environ.get("PLEX_URL", "http://localhost:32400")
TOKEN = os.environ["PLEX_TOKEN"]
SECTION = os.environ.get("PLEX_SECTION", "2")
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "one-pace-seasons.json")


def call(path, params=None, method="GET"):
    q = dict(params or {}); q["X-Plex-Token"] = TOKEN
    req = urllib.request.Request(f"{URL}{path}?{urllib.parse.urlencode(q)}", method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main():
    only = int(sys.argv[sys.argv.index("--only") + 1]) if "--only" in sys.argv else None
    dry = "--dry-run" in sys.argv
    data = json.load(open(DATA))
    show = os.environ.get("PLEX_SHOW")
    if not show:
        root = ET.fromstring(call(f"/library/sections/{SECTION}/all", {"title": "One Pace", "type": 2}))
        show = root.find("Directory").get("ratingKey")
    seasons = ET.fromstring(call(f"/library/metadata/{show}/children"))
    for d in seasons.findall("Directory"):
        idx = d.get("index")
        if idx is None or idx not in data or (only and int(idx) != only):
            continue
        want = data[idx]
        print(f"season {idx}: {d.get('title')!r} -> {want['title']!r}")
        if dry:
            continue
        call(f"/library/sections/{SECTION}/all", {
            "type": 3, "id": d.get("ratingKey"),
            "title.value": want["title"], "title.locked": 1,
            "summary.value": want["summary"], "summary.locked": 1}, method="PUT")


main()
