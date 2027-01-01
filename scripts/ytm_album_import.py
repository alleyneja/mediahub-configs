#!/usr/bin/env python3
"""Import albums that are NOT in MusicBrainz/Lidarr from YouTube Music.

Runs on i7. For each YouTube Music album id (MPREb_...):
  1. look up title/artist/year/tracks with ytmusicapi inside the lidarr-downloader container
  2. hand the track list to the downloader's own playlist importer (same fallback
     YouTube clients as the Lidarr route; plain yt-dlp gets 403s with no audio)
  3. wait for it to finish (one album at a time; the downloader runs one job)
  4. copy the result to MUSIC_ROOT/<Artist>/<Album> (<Year>)/, verify the file count,
     delete the downloader's temp copy, and ask Plex to scan only that artist folder

Why: Lidarr/lidarr-downloader only handle albums MusicBrainz knows. Parang and some
mariachi albums are missing there, and `playlist_to_library` is off, so the importer
leaves files in the downloads folder.

Usage:
  ytm_album_import.py MPREb_xxx [MPREb_yyy ...] [--dry-run] [--no-plex-scan]

Needs: docker access to lidarr-downloader (API on 127.0.0.1:5005) and ssh to r9 (Plex)
with key auth. The Plex token is read on r9 into a shell variable and never printed.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

DOWNLOADER = "http://127.0.0.1:5005"
CONTAINER = "lidarr-downloader"
DL_BASE = "/mnt/media/downloads/complete/lidarr-ytdl"
MUSIC_ROOT = "/mnt/media/music"
PLEX_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "HostKeyAlias=192.168.0.149", "jay@192.168.0.22"]
PLEX_MUSIC_ROOT = "/data/media/music"  # same folder as MUSIC_ROOT, as Plex sees it

LOOKUP = r"""
import sys, json
from ytmusicapi import YTMusic
a = YTMusic().get_album(sys.argv[1])
print(json.dumps({
  "title": a["title"], "year": a.get("year") or "",
  "artist": a["artists"][0]["name"] if a.get("artists") else "Various Artists",
  "thumb": a["thumbnails"][-1]["url"] if a.get("thumbnails") else "",
  "playlist": a.get("audioPlaylistId") or "",
  "tracks": [{"url": "https://www.youtube.com/watch?v=" + t["videoId"], "title": t["title"]}
             for t in a["tracks"] if t.get("videoId")],
}))
"""


def safe_name(s):
    return re.sub(r'[<>:"/\\|?*]', "_", s).strip().rstrip(".")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def lookup(album_id):
    out = subprocess.run(["docker", "exec", "-i", CONTAINER, "python3", "-", album_id],
                         input=LOOKUP, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"lookup failed for {album_id}: {out.stderr.strip()[-300:]}")
    return json.loads(out.stdout)


def api(path, body=None):
    req = urllib.request.Request(
        DOWNLOADER + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"success": False, "message": f"HTTP {e.code}"}


def wait_idle():
    while api("/api/download/status").get("active"):
        time.sleep(15)


def find_temp_dir(artist, title):
    """Locate the importer's output without guessing its filename sanitising."""
    for a in os.listdir(DL_BASE):
        if norm(a) != norm(artist):
            continue
        for b in os.listdir(os.path.join(DL_BASE, a)):
            p = os.path.join(DL_BASE, a, b)
            if os.path.isdir(p) and norm(b).startswith(norm(title)):
                return p
    return None


def plex_scan(folder_under_music):
    path = PLEX_MUSIC_ROOT + "/" + folder_under_music
    quoted = urllib.request.quote(path, safe="")
    remote = ('T=$(docker exec plex grep -o "PlexOnlineToken=\\"[^\\"]*\\"" '
              '"/config/Library/Application Support/Plex Media Server/Preferences.xml" | cut -d\\" -f2); '
              '[ -n "$T" ] && curl -s -m 30 -o /dev/null -w "%{http_code}" '
              f'"http://localhost:32400/library/sections/3/refresh?path={quoted}&X-Plex-Token=$T"')
    try:
        r = subprocess.run(PLEX_SSH + [remote], capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return "timed out"
    return r.stdout.strip() or r.stderr.strip()[-120:]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("album_ids", nargs="+", help="YouTube Music album ids, MPREb_...")
    ap.add_argument("--dry-run", action="store_true", help="look up and report only")
    ap.add_argument("--no-plex-scan", action="store_true")
    args = ap.parse_args()

    for album_id in args.album_ids:
        info = lookup(album_id)
        year = str(info["year"])
        dest_rel = os.path.join(safe_name(info["artist"]),
                                safe_name(info["title"]) + (f" ({year})" if year else ""))
        dest = os.path.join(MUSIC_ROOT, dest_rel)
        print(f"{album_id}: {info['artist']} - {info['title']} ({year}) {len(info['tracks'])} tracks -> {dest_rel}")
        if os.path.isdir(dest) and os.listdir(dest):
            print("  already in the library, skipping")
            continue
        if args.dry_run:
            continue

        wait_idle()
        resp = api("/api/youtube/playlist/download", {
            "artist_name": info["artist"], "album_title": info["title"],
            "entries": info["tracks"], "thumbnail_url": info["thumb"],
            "source_url": "https://music.youtube.com/playlist?list=" + info["playlist"]})
        if not resp.get("success"):
            print("  downloader refused:", resp.get("message"))
            continue
        time.sleep(20)
        wait_idle()

        src = find_temp_dir(info["artist"], info["title"])
        if not src:
            print("  no output folder found in the downloads area; check the downloader log")
            continue
        want = len(info["tracks"])
        os.makedirs(dest)
        for f in os.listdir(src):
            shutil.copy2(os.path.join(src, f), dest)
        got = [f for f in os.listdir(dest) if f.lower().endswith((".mp3", ".m4a", ".opus", ".flac"))]
        if len(os.listdir(dest)) != len(os.listdir(src)):
            print("  copy count mismatch; temp folder kept at", src)
            continue
        # src is under DL_BASE/<artist>/<album>; refuse to delete anything shallower
        rel = os.path.relpath(src, DL_BASE)
        if rel.count(os.sep) == 1 and not rel.startswith(".."):
            shutil.rmtree(src)
        print(f"  imported {len(got)} of {want} tracks")
        if not args.no_plex_scan:
            print("  plex scan:", plex_scan(safe_name(info["artist"])))


if __name__ == "__main__":
    sys.exit(main())
