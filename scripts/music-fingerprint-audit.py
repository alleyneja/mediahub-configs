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
       match:title      same song title, different recording (remaster, edition, live take),
                        credited to the same artist
       suspect:artist   same song title, but every such recording is by someone else: a cover or a
                        namesake (lidarr-downloader once took Wyclef Jean's "Thug Angels" for Ye
                        "Thug Angel"). The artist's MusicBrainz aliases count ("Ye" = "Kanye West").
       mismatch:shuffled   confidently another track OF THE SAME ALBUM (tracks swapped/offset)
       mismatch:other      confidently a different song altogether
       unknown:*        no fingerprint data, low score, or recordings without titles
       suspect:length   AcoustID passed it, but the album's lengths say the files are shuffled (below)
       damaged          fpcalc failed and a full ffmpeg decode finds > 3 real errors or stops > 5 s
                        short (#94). If the decode is only glitchy or clean, the file is fingerprinted
                        from ffmpeg's decoded audio instead and judged as usual (note says so).
  4. Album length check. AcoustID can agree with a WRONG label: American Authors "Oh, What a Life"
     circulates as a release whose files are in alphabetical order under track-order titles, and
     enough people submitted it that AcoustID "matched" 4 of its wrong files. So, per album: if the
     files' lengths fit a reordering of the album's tracks much better than their own titles (see
     length_suspects), the files AcoustID passed that the reordering moves become suspects.
     A single file's length never decides on its own: MusicBrainz lengths are one edition's (the
     lidarr-ytdl audit deleted good tracks that way), and a different edition is off everywhere
     without fitting the other titles. Alternate/translated titles can show as mismatch: review
     before acting.

Fingerprints and lookups are cached in --home (default ~/music-audit/cache.db): unchanged files
(same path, size, mtime) are not re-fingerprinted, and a lookup older than --max-age days is redone.
The report goes to ~/logs/music-audit/report-YYYYMMDD-HHMMSS.csv, with a per-album summary on stdout.

Library-structure checks (music_library_checks.py: Plex split/mixed/repeated/duplicate albums,
incomplete Lidarr albums with reasons) run at the end of every full run and take ~2 minutes alone
with --checks-only. They go to ~/logs/music-audit/checks-YYYYMMDD-HHMMSS.csv.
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

# Same artist rule as lidarr-downloader's right-song guard, so both judge alike (#92).
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "stacks/lidarr-ytdl/patches"))
from match_guard import artists_close  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import music_library_checks  # noqa: E402

LIDARR = "http://127.0.0.1:8686/api/v1"
LIDARR_CONFIG = "/srv/docker/lidarr/config.xml"
YTDL_CONFIG = "/srv/docker/lidarr-ytdl/config/config.json"
CONTAINER_ROOT, HOST_ROOT = "/data/music", "/mnt/media/music"
ACOUSTID = "https://api.acoustid.org/v2/lookup"
MUSICBRAINZ = "https://musicbrainz.org/ws/2/artist/"
NO_ARTIST_CHECK = {"various artists", "soundtrack", "various"}  # compilations: no single artist to expect
CONFIDENT = 0.85  # AcoustID result score needed to call something a mismatch
MIN_SCORE = 0.5  # best result below this = no usable data
TIER = 0.05  # results within this of the best score form the top tier that decides
PACE = 0.34  # seconds between AcoustID requests (their limit is 3/s)
LEN_OFF = 5.0  # s: file this far from its own track's length...
LEN_FITS = 2.0  # s: ...and this close to another track of the same album = length suspect
LEN_MIN_SUSPECTS = 2  # one odd length is an edit or a different edition; two or more is a shuffle
LEN_ALBUM_FIT = 0.8  # share of the album that must fit the reordering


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
                "container_path": f["path"], "artist": ar["artistName"], "artist_mbid": ar.get("foreignArtistId"),
                "title": t["title"],
                "recording": t.get("foreignRecordingId"), "disc": t.get("mediumNumber"),
                "track": t.get("absoluteTrackNumber"), "expected_s": (t.get("duration") or 0) / 1000,
                "siblings": siblings, "album_id": t["albumId"],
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
    db.execute("""CREATE TABLE IF NOT EXISTS aliases (
        mbid TEXT PRIMARY KEY, at TEXT, names TEXT)""")
    return db


class Aliases:
    """An artist's MusicBrainz name + aliases, fetched only when the plain artist check fails,
    cached in cache.db. MusicBrainz allows 1 request/s."""

    def __init__(self, db, dblock):
        self.db, self.dblock, self.lock, self.last = db, dblock, threading.Lock(), 0.0

    def __call__(self, info):
        mbid = info.get("artist_mbid")
        if not mbid:
            return []
        with self.dblock:
            hit = self.db.execute("SELECT names FROM aliases WHERE mbid=?", (mbid,)).fetchone()
        if hit:
            return json.loads(hit[0])
        with self.lock:
            wait = self.last + 1.1 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            try:
                req = urllib.request.Request(MUSICBRAINZ + mbid + "?inc=aliases&fmt=json",
                                             headers={"User-Agent": "music-fingerprint-audit/1.0"})
                j = json.load(urllib.request.urlopen(req, timeout=30))
            except Exception:
                return []  # not cached: try again next run
        names = sorted({j.get("name", "")} | {a.get("name", "") for a in j.get("aliases") or []} - {""})
        with self.dblock:
            self.db.execute("INSERT OR REPLACE INTO aliases VALUES (?,?,?)",
                            (mbid, dt.datetime.now().isoformat(timespec="seconds"), json.dumps(names)))
            self.db.commit()
        return names


# ---------- fingerprint + lookup ----------

def fingerprint(container_path):
    out = subprocess.run(["docker", "exec", "lidarr", "fpcalc", "-json", "-length", "120", container_path],
                         capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise FpcalcError("fpcalc: " + (out.stderr or out.stdout).strip()[-200:])
    j = json.loads(out.stdout)
    return float(j["duration"]), j["fingerprint"]


class FpcalcError(RuntimeError):
    pass


# ---------- decode health (issue #94) ----------
# fpcalc gives up on the first decode error. Of 229 files it failed on (Dec 4), 100 decode fine with
# ffmpeg (only timestamp or cover-art warnings), 47 have 1-3 errors at full length (a click at most) and
# 82 are really damaged. So a failed fpcalc is checked with a full ffmpeg decode of the audio stream:
# damaged files get their own verdict; the rest are fingerprinted from ffmpeg's decoded audio instead.

# ffmpeg lines that are not damage: timestamp warnings, cover-art (mjpeg) noise, and per-error follow-ups
BENIGN_DECODE = re.compile(r"non monotonically|APP fields|Error submitting packet|Error while decoding|"
                           r"Decoding error|Task finished|Terminating thread|Nothing was written|"
                           r"Error during demuxing")
DAMAGE_ERRORS = 3    # more real decode errors than this = damaged
DAMAGE_SHORT_S = 5   # decoding stops this much before the expected length = damaged (truncated)


def parse_decode_log(stderr):
    """(real error lines, seconds decoded) from `ffmpeg -v error -stats ... -f null -` stderr."""
    t = re.findall(r"time=(\d+):(\d+):([\d.]+)", stderr)
    decoded = int(t[-1][0]) * 3600 + int(t[-1][1]) * 60 + float(t[-1][2]) if t else 0.0
    lines = [ln for ln in re.split(r"[\r\n]+", stderr) if ln.strip() and "time=" not in ln and "size=" not in ln]
    return sum(1 for ln in lines if not BENIGN_DECODE.search(ln)), decoded


def decode_class(errors, decoded_s, expected_s):
    """'damaged', 'glitch' (a few errors, full length) or 'clean'."""
    if errors > DAMAGE_ERRORS or (expected_s and decoded_s < expected_s - DAMAGE_SHORT_S):
        return "damaged"
    return "glitch" if errors else "clean"


def decode_health(host):
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-stats", "-i", host, "-map", "0:a:0", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace", timeout=600)
    return parse_decode_log(out.stderr)


def fingerprint_via_ffmpeg(host):
    """fpcalc on ffmpeg's decoded audio: ffmpeg skips past bad frames where fpcalc stops."""
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", host],
                           capture_output=True, text=True, timeout=120)
    duration = float(probe.stdout.strip() or 0)
    dec = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "quiet", "-i", host, "-map", "0:a:0", "-t", "120",
                            "-f", "s16le", "-ac", "2", "-ar", "44100", "-"], stdout=subprocess.PIPE)
    out = subprocess.run(["docker", "exec", "-i", "lidarr", "fpcalc", "-format", "s16le", "-rate", "44100",
                          "-channels", "2", "-json", "-length", "120", "-"],
                         stdin=dec.stdout, capture_output=True, text=True, timeout=300)
    dec.stdout.close()
    dec.wait()
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError("fpcalc via ffmpeg: " + (out.stderr or out.stdout).strip()[-200:])
    return duration, json.loads(out.stdout)["fingerprint"]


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


def judge(info, results, aliases=None):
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
    same = [rec for rec in titled if same_title(rec["title"], info["title"])]
    if same:
        # The artist may sit on any confident result, not only the top tier: a Sinatra
        # fingerprint often lists a Bing Crosby cover first.
        same += [rec for r in results if r.get("score", 0) >= CONFIDENT
                 for rec in r.get("recordings", []) if rec.get("title") and rec not in same
                 and same_title(rec["title"], info["title"])]
        credited = [rec for rec in same if artists(rec)]
        if not credited or norm(info["artist"]) in {norm(x) for x in NO_ARTIST_CHECK}:
            return "match:title", same[0]["title"], artists(same[0]), best, ""
        ok = next((rec for rec in credited if artists_close(info["artist"], artists(rec))), None)
        if not ok and aliases:
            names = aliases(info)
            ok = next((rec for rec in credited for n in names if artists_close(n, artists(rec))), None)
        if ok:
            return "match:title", ok["title"], artists(ok), best, ""
        return ("suspect:artist", credited[0]["title"], artists(credited[0]), best,
                f"same title, but AcoustID credits {artists(credited[0])}")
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


def length_suspects(rows):
    """{row index: note} for files whose album's lengths say "shuffled" (step 4).

    rows: [(host, info, duration, verdict)]. Album test: pair files with tracks one to one, closest
    lengths first. It is a shuffle only if nearly the whole album fits that pairing (>= LEN_ALBUM_FIT
    of files within LEN_FITS) and at least LEN_MIN_SUSPECTS more files fit it than fit their own
    titles. A different edition (every track a bit longer) fits neither, so it is not flagged;
    checking files one by one flagged 7 of 11 tracks of such an edition in testing. Suspects are
    the files paired with another track while > LEN_OFF from their own. Only files AcoustID passed
    (match:*) are returned: the others are already flagged or have no data, and length alone must
    not condemn a file."""
    albums = {}
    for i, (_, info, dur, _) in enumerate(rows):
        if dur and info["expected_s"]:
            albums.setdefault(info["album_id"], []).append(i)
    out = {}
    for idx in albums.values():
        if len(idx) < 3:
            continue
        exp = {i: rows[i][1]["expected_s"] for i in idx}
        pairs = sorted((abs(rows[i][2] - exp[j]), i, j) for i in idx for j in idx)
        pair, used = {}, set()
        for err, i, j in pairs:  # greedy one-to-one, closest first
            if i not in pair and j not in used:
                pair[i] = j
                used.add(j)
        fit_pair = sum(abs(rows[i][2] - exp[pair[i]]) <= LEN_FITS for i in idx)
        fit_own = sum(abs(rows[i][2] - exp[i]) <= LEN_FITS for i in idx)
        if fit_pair < LEN_ALBUM_FIT * len(idx) or fit_pair - fit_own < LEN_MIN_SUSPECTS:
            continue
        def closed(i):
            """True if i's reordering cycle (i's file sits in j's slot, j's file in k's, ... back to
            i) holds together: every link within LEN_OFF. A real shuffle moves files in closed
            cycles. In big or uniform albums (a 168-track Ace of Base box, 2.5-min oldies)
            lengths also fit other tracks BY CHANCE, but those chance pairings don't close up."""
            k, seen = i, set()
            while True:
                seen.add(k)
                if abs(rows[k][2] - exp[pair[k]]) > LEN_OFF:
                    return False
                k = pair[k]
                if k == i:
                    return True
                if k in seen:
                    return False

        for i in idx:
            j, dur = pair[i], rows[i][2]
            if j != i and abs(dur - exp[i]) > LEN_OFF and abs(dur - exp[j]) <= LEN_FITS \
                    and rows[i][3].startswith("match") and closed(i):
                o, me = rows[j][1], rows[i][1]
                out[i] = (f"{dur:.0f}s vs own {me['expected_s']:.0f}s; fits track {o['disc']}-{o['track']} "
                          f"'{o['title']}' ({o['expected_s']:.0f}s); album: {fit_pair}/{len(idx)} fit a "
                          f"reordering, {fit_own} fit as labelled")
    return out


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
    ap.add_argument("--checks-only", action="store_true", help="only the library-structure checks (fast)")
    ap.add_argument("--no-checks", action="store_true", help="skip the library-structure checks")
    a = ap.parse_args()
    os.makedirs(a.home, exist_ok=True)
    os.makedirs(a.report_dir, exist_ok=True)
    if a.checks_only:
        return library_checks(a.report_dir)

    db = open_cache(os.path.join(a.home, "cache.db"))
    dblock = threading.Lock()
    aid = AcoustID(json.load(open(YTDL_CONFIG))["acoustid_api_key"])
    names_for = Aliases(db, dblock)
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
            return host, info, 0.0, ("error", "", "", 0.0, f"missing on disk: {e}")
        with dblock:
            row = db.execute("SELECT mtime_ns, size, duration, fingerprint FROM fp WHERE path=?", (host,)).fetchone()
        decode_note = ""
        try:
            if row and row[0] == st.st_mtime_ns and row[1] == st.st_size:
                duration, fp = row[2], row[3]
            else:
                try:
                    duration, fp = fingerprint(info["container_path"])
                except FpcalcError as e:
                    errors, decoded = decode_health(host)
                    cls = decode_class(errors, decoded, info["expected_s"])
                    if cls == "damaged":
                        return host, info, decoded, ("damaged", "", "", 0.0,
                                                     f"{errors} decode errors, decodes {decoded:.0f}s of "
                                                     f"{info['expected_s']:.0f}s; {e}"[:200])
                    duration, fp = fingerprint_via_ffmpeg(host)
                    decode_note = f"fpcalc failed, fingerprinted via ffmpeg ({errors} decode errors)"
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
            verdict = judge(info, results, names_for)
            if decode_note:
                verdict = verdict[:4] + ("; ".join(x for x in (verdict[4], decode_note) if x),)
            return host, info, duration, verdict
        except Exception as e:
            return host, info, 0.0, ("error", "", "", 0.0, repr(e)[:200])

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    report = os.path.join(a.report_dir, f"report-{stamp}.csv")
    counts, by_album, rows = {}, {}, []
    with concurrent.futures.ThreadPoolExecutor(a.workers) as pool:
        for r in pool.map(work, items):
            rows.append(r)
            counts[r[3][0]] = counts.get(r[3][0], 0) + 1
            if len(rows) % 500 == 0:
                log(f"{len(rows)}/{len(items)} checked  {json.dumps(counts)}")
    # the length check needs the whole album, so the report is written once everything is judged
    suspects = length_suspects([(h, i, d, j[0]) for h, i, d, j in rows])
    counts = {}
    with open(report, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["verdict", "artist", "album_dir", "disc", "track", "expected_title", "acoustid_title",
                    "acoustid_artist", "score", "note", "path", "file_s", "expected_s"])
        for n, (host, info, dur, (verdict, at, aa, score, note)) in enumerate(rows):
            if n in suspects:
                verdict, note = "suspect:length", f"AcoustID said {verdict}; length {suspects[n]}"
            album_dir = os.path.dirname(host)[len(HOST_ROOT) + 1:]
            w.writerow([verdict, info["artist"], album_dir, info["disc"], info["track"], info["title"],
                        at, aa, f"{score:.2f}", note, host, f"{dur:.1f}", f"{info['expected_s']:.1f}"])
            counts[verdict] = counts.get(verdict, 0) + 1
            alb = by_album.setdefault(album_dir, {"n": 0, "bad": 0, "unknown": 0})
            alb["n"] += 1
            alb["bad"] += verdict.startswith(("mismatch", "suspect", "damaged"))
            alb["unknown"] += verdict.startswith("unknown")
    print(f"report: {report}")
    print("verdicts: " + json.dumps(dict(sorted(counts.items()))))
    flagged = sorted(((v["bad"], k, v) for k, v in by_album.items() if v["bad"]), reverse=True)
    print(f"albums with mismatches: {len(flagged)}")
    for bad, album, v in flagged[:60]:
        print(f"  {bad:3}/{v['n']:3} mismatched or length-suspect ({v['unknown']} unknown)  {album}")
    if not a.no_checks and not (a.artist or a.album or a.limit):
        library_checks(a.report_dir)
    return 0


def library_checks(report_dir):
    """Plex/Lidarr structure checks (music_library_checks.py), written to checks-<stamp>.csv."""
    key = lidarr_key()
    rows = music_library_checks.run(lambda path: lidarr(path, key), log)
    report = os.path.join(report_dir, f"checks-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.csv")
    with open(report, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["check", "artist", "album", "detail"])
        w.writerows(rows)
    counts = {}
    for r in rows:
        counts[r[0]] = counts.get(r[0], 0) + 1
    print(f"checks report: {report}")
    print("checks: " + json.dumps(dict(sorted(counts.items()))))
    for check, artist, album, detail in rows:
        if check != "lidarr:incomplete":
            print(f"  {check:15} {artist} | {album}: {detail[:160]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
