#!/usr/bin/env python3
"""Check that each music file's audio really is the song its title says (mediahub-issues #92).

REPORT ONLY: never deletes, moves, renames or re-imports anything.

Some albums hold the wrong audio under the right titles (American Authors "Oh, What a Life",
Jimmy Cliff "The Best of Jimmy Cliff"). Lidarr's own fingerprinting runs on new imports only
(allowFingerprinting = newFiles), and lidarr-downloader only checks its own YouTube downloads, so
nothing ever re-checked the existing library.

Per Lidarr track file:
  1. fpcalc (inside the lidarr container; the host has none) fingerprints the first 120 s.
  2. AcoustID lookup (lidarr-downloader's application key, read from its config; <= 3 req/s)
     returns the MusicBrainz recordings that audio belongs to.
  3. Verdict against what Lidarr expects for that file:
       match:recording  Lidarr's expected recording id is among AcoustID's recordings
       match:title      same song title, different recording (remaster, edition, live take)
       mismatch:shuffled   confidently another track OF THE SAME ALBUM (tracks swapped/offset)
       mismatch:other      confidently a different song altogether
       unknown:*        no fingerprint data, low score, or recordings without titles
Length is NOT used to decide: MusicBrainz lengths are one edition's (the lidarr-ytdl audit deleted
good tracks that way). Alternate/translated titles can show as mismatch: review before acting.

Fingerprints and lookups are cached in --home (default ~/music-audit/cache.db): unchanged files
(same path, size, mtime) are not re-fingerprinted, and a lookup older than --max-age days is redone.
The report goes to ~/logs/music-audit/report-YYYYMMDD-HHMMSS.csv, with a per-album summary on stdout.
"""
import argparse
import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

LIDARR = "http://127.0.0.1:8686/api/v1"
LIDARR_CONFIG = "/srv/docker/lidarr/config.xml"
YTDL_CONFIG = "/srv/docker/lidarr-ytdl/config/config.json"
CONTAINER_ROOT, HOST_ROOT = "/data/music", "/mnt/media/music"
ACOUSTID = "https://api.acoustid.org/v2/lookup"
CONFIDENT = 0.85  # AcoustID result score needed to call something a mismatch
MIN_SCORE = 0.5  # best result below this = no usable data
TIER = 0.05  # results within this of the best score form the top tier that decides
PACE = 0.34  # seconds between AcoustID requests (their limit is 3/s)


def log(msg):
    print(f"{dt.datetime.now():%H:%M:%S} {msg}", file=sys.stderr, flush=True)


def norm(title):
    """Comparable title: no accents, (feat. ...)/[...]/(remaster...) parts, punctuation or case."""
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", t)
    t = re.sub(r"\b(feat|ft|featuring)\b.*", " ", t)
    t = t.replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", t)


def same_title(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.9


# ---------- inputs ----------

def lidarr_key():
    return re.search(r"<ApiKey>([^<]+)</ApiKey>", open(LIDARR_CONFIG).read()).group(1)


def lidarr(path, key):
    req = urllib.request.Request(f"{LIDARR}{path}", headers={"X-Api-Key": key})
    return json.load(urllib.request.urlopen(req, timeout=120))


def expected_tracks(key, artist_filter, album_filter):
    """[(host_path, info)] for every Lidarr track file, with what it is supposed to be."""
    out = []
    artists = lidarr("/artist", key)
    if artist_filter:
        artists = [a for a in artists if artist_filter.lower() in a["artistName"].lower()]
    for i, ar in enumerate(artists):
        tracks = lidarr(f"/track?artistId={ar['id']}", key)
        files = {f["id"]: f for f in lidarr(f"/trackfile?artistId={ar['id']}", key)}
        albums = {}
        for t in tracks:
            albums.setdefault(t["albumId"], []).append(t)
        for t in tracks:
            f = files.get(t.get("trackFileId"))
            if not t.get("hasFile") or not f:
                continue
            if album_filter and album_filter.lower() not in f["path"].lower():
                continue
            host = HOST_ROOT + f["path"][len(CONTAINER_ROOT):] if f["path"].startswith(CONTAINER_ROOT) else f["path"]
            siblings = [(s["mediumNumber"], s["absoluteTrackNumber"], s["title"]) for s in albums[t["albumId"]]
                        if s["id"] != t["id"]]
            out.append((host, {
                "container_path": f["path"], "artist": ar["artistName"], "title": t["title"],
                "recording": t.get("foreignRecordingId"), "disc": t.get("mediumNumber"),
                "track": t.get("absoluteTrackNumber"), "expected_s": (t.get("duration") or 0) / 1000,
                "siblings": siblings,
            }))
        if (i + 1) % 100 == 0:
            log(f"lidarr: {i + 1}/{len(artists)} artists read")
    return out


# ---------- cache ----------

def open_cache(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("""CREATE TABLE IF NOT EXISTS fp (
        path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, duration REAL, fingerprint TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS lookup (
        fp_sha1 TEXT PRIMARY KEY, at TEXT, results TEXT)""")
    return db


# ---------- fingerprint + lookup ----------

def fingerprint(container_path):
    out = subprocess.run(["docker", "exec", "lidarr", "fpcalc", "-json", "-length", "120", container_path],
                         capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise RuntimeError("fpcalc: " + (out.stderr or out.stdout).strip()[-200:])
    j = json.loads(out.stdout)
    return float(j["duration"]), j["fingerprint"]


class AcoustID:
    def __init__(self, key):
        self.key, self.lock, self.last = key, threading.Lock(), 0.0

    def lookup(self, duration, fp):
        data = urllib.parse.urlencode({"client": self.key, "meta": "recordings compress",
                                       "duration": int(duration), "fingerprint": fp,
                                       "format": "json"}).encode()
        for attempt in range(5):
            with self.lock:  # global pacing across threads
                wait = self.last + PACE - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self.last = time.monotonic()
            try:
                r = json.load(urllib.request.urlopen(urllib.request.Request(ACOUSTID, data=data), timeout=60))
                if r.get("status") == "ok":
                    return r.get("results", [])
                err = r.get("error", {})
                if err.get("code") in (4, 5, 6):  # bad key / bad params: retrying won't help
                    raise RuntimeError(f"acoustid error {err}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                pass
            time.sleep(5 * 2 ** attempt)
        raise RuntimeError("acoustid: no answer after retries")


def judge(info, results):
    """(verdict, acoustid_title, acoustid_artist, score, note)

    Only the TOP TIER of results (within TIER of the best score) decides anything. Lower results
    can carry mislinked recordings: Jimmy Cliff "The Harder They Come" came back with a 0.85
    result that also listed "Many Rivers to Cross", which once flagged it as a shuffled track."""
    best = max((r.get("score", 0) for r in results), default=0)
    if best < MIN_SCORE:
        return "unknown:no-data", "", "", best, ""
    top = [r for r in results if r.get("score", 0) >= best - TIER]
    recs = [rec for r in top for rec in r.get("recordings", [])]
    if not recs:
        return "unknown:no-recordings", "", "", best, ""
    if info["recording"] and any(rec.get("id") == info["recording"] for rec in recs):
        rec = next(rec for rec in recs if rec.get("id") == info["recording"])
        return "match:recording", rec.get("title", ""), artists(rec), best, ""
    titled = [rec for rec in recs if rec.get("title")]
    if not titled:
        return "unknown:untitled", "", "", best, ""
    for rec in titled:
        if same_title(rec["title"], info["title"]):
            return "match:title", rec["title"], artists(rec), best, ""
    # most common title in the top tier = what the audio is
    names = {}
    for rec in titled:
        names.setdefault(norm(rec["title"]), []).append(rec)
    main = max(names.values(), key=len)[0]
    if best < CONFIDENT:
        return "unknown:low-score", main["title"], artists(main), best, ""
    for disc, num, title in info["siblings"]:  # dominant title only: the top tier can still hold a mislink
        if same_title(main["title"], title):
            return "mismatch:shuffled", main["title"], artists(main), best, f"sounds like track {disc}-{num} '{title}'"
    return "mismatch:other", main["title"], artists(main), best, ""


def artists(rec):
    return ", ".join(a.get("name", "") for a in rec.get("artists", []))


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--artist", help="only artists whose name contains this")
    ap.add_argument("--album", help="only files whose path contains this")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4, help="parallel fpcalc runs")
    ap.add_argument("--max-age", type=int, default=90, help="redo AcoustID lookups older than this (days)")
    ap.add_argument("--home", default=os.path.expanduser("~/music-audit"))
    ap.add_argument("--report-dir", default=os.path.expanduser("~/logs/music-audit"))
    a = ap.parse_args()
    os.makedirs(a.home, exist_ok=True)
    os.makedirs(a.report_dir, exist_ok=True)

    db = open_cache(os.path.join(a.home, "cache.db"))
    dblock = threading.Lock()
    aid = AcoustID(json.load(open(YTDL_CONFIG))["acoustid_api_key"])
    log("reading Lidarr")
    items = expected_tracks(lidarr_key(), a.artist, a.album)
    if a.limit:
        items = items[:a.limit]
    log(f"{len(items)} track files to check")
    cutoff = (dt.datetime.now() - dt.timedelta(days=a.max_age)).isoformat()

    def work(item):
        host, info = item
        try:
            st = os.stat(host)
        except OSError as e:
            return host, info, ("error", "", "", 0.0, f"missing on disk: {e}")
        with dblock:
            row = db.execute("SELECT mtime_ns, size, duration, fingerprint FROM fp WHERE path=?", (host,)).fetchone()
        try:
            if row and row[0] == st.st_mtime_ns and row[1] == st.st_size:
                duration, fp = row[2], row[3]
            else:
                duration, fp = fingerprint(info["container_path"])
                with dblock:
                    db.execute("INSERT OR REPLACE INTO fp VALUES (?,?,?,?,?)",
                               (host, st.st_mtime_ns, st.st_size, duration, fp))
                    db.commit()
            key = hashlib.sha1(fp.encode()).hexdigest()
            with dblock:
                hit = db.execute("SELECT at, results FROM lookup WHERE fp_sha1=?", (key,)).fetchone()
            if hit and hit[0] >= cutoff:
                results = json.loads(hit[1])
            else:
                results = aid.lookup(duration, fp)
                with dblock:
                    db.execute("INSERT OR REPLACE INTO lookup VALUES (?,?,?)",
                               (key, dt.datetime.now().isoformat(timespec="seconds"), json.dumps(results)))
                    db.commit()
            return host, info, judge(info, results)
        except Exception as e:
            return host, info, ("error", "", "", 0.0, repr(e)[:200])

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    report = os.path.join(a.report_dir, f"report-{stamp}.csv")
    counts, by_album, done = {}, {}, 0
    with open(report, "w", newline="") as fh, concurrent.futures.ThreadPoolExecutor(a.workers) as pool:
        w = csv.writer(fh)
        w.writerow(["verdict", "artist", "album_dir", "disc", "track", "expected_title", "acoustid_title",
                    "acoustid_artist", "score", "note", "path"])
        for host, info, (verdict, at, aa, score, note) in pool.map(work, items):
            album_dir = os.path.dirname(host)[len(HOST_ROOT) + 1:]
            w.writerow([verdict, info["artist"], album_dir, info["disc"], info["track"], info["title"],
                        at, aa, f"{score:.2f}", note, host])
            counts[verdict] = counts.get(verdict, 0) + 1
            alb = by_album.setdefault(album_dir, {"n": 0, "bad": 0, "unknown": 0})
            alb["n"] += 1
            alb["bad"] += verdict.startswith("mismatch")
            alb["unknown"] += verdict.startswith("unknown")
            done += 1
            if done % 500 == 0:
                log(f"{done}/{len(items)} checked  {json.dumps(counts)}")
    print(f"report: {report}")
    print("verdicts: " + json.dumps(dict(sorted(counts.items()))))
    flagged = sorted(((v["bad"], k, v) for k, v in by_album.items() if v["bad"]), reverse=True)
    print(f"albums with mismatches: {len(flagged)}")
    for bad, album, v in flagged[:60]:
        print(f"  {bad:3}/{v['n']:3} mismatched ({v['unknown']} unknown)  {album}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
