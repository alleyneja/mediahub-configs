"""Library-structure checks for the music audit (Dec 4 2026, #92 follow-up).

REPORT ONLY: never merges, moves, deletes or re-imports anything.

The fingerprint audit asks "is each file the right song?". These checks ask "does the library
hang together?", which nothing else watched:

  plex:split       one album folder shows as 2+ albums in Plex. Plex scanned while lidarr-downloader
                   was copying, or while Lidarr was renaming/retagging (DRAM "Big Baby D.R.A.M.",
                   Dido "Life for Rent", Green Day "American Idiot", Dec 4). Fix: merge in Plex.
  plex:mixed       one Plex album holds tracks from 2+ album folders (Collective Soul 1995 + 2009,
                   both called "Collective Soul"). Plex /split does nothing for music: move the
                   folders out, scan, empty trash, move back, scan.
  plex:repeat      every song of a Plex album appears on two discs: the same audio twice
                   (Nat King Cole "The Christmas Song" as a hybrid SACD: CD layer + SACD layer).
  plex:duplicate   same artist and title in Plex from different folders: possibly two editions of one
                   album (Lady Gaga "The Fame" deluxe vs "The Fame Monster"). Many are real, distinct
                   albums (Fleetwood Mac "Greatest Hits" 1971 vs 1988): list those in
                   music-known-duplicates.txt once reviewed and they stop being reported.
  lidarr:incomplete  a monitored album with some but not all tracks, with the reason per missing
                   track (downloader gave up, still queued, never tried, owned on another album) and
                   a hint when another edition matches what is there (Dido "Life for Rent": 8 of a
                   19-track Russian edition).

Pure functions take plain dicts so test_music_library_checks.py can run them without any server.
"""
import json
import os
import re
import sqlite3
import sys
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "stacks/lidarr-ytdl/patches"))
from edition_guard import base_title, skips_owned_titles  # noqa: E402

PLEX = "http://192.168.0.22:32400"  # LAN reads need no token
PLEX_MUSIC_SECTION = 3
PLEX_ROOT = "/data/media/music"
YTDL_DB = "/srv/docker/lidarr-ytdl/config/lidarr-downloader.db"
KNOWN_DUPLICATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music-known-duplicates.txt")


def album_folder(path, root=PLEX_ROOT):
    """(artist dir, album dir) for a track path; disc subfolders belong to their album."""
    rel = path[len(root):].lstrip("/") if path.startswith(root) else path.lstrip("/")
    parts = rel.split("/")
    return tuple(parts[:2]) if len(parts) >= 3 else None


def plex_findings(tracks, known=frozenset()):
    """tracks: Plex track dicts (type=10 listing). Returns [(check, artist, album, detail)]."""
    by_folder, by_album, info = {}, {}, {}
    for t in tracks:
        try:
            path = t["Media"][0]["Part"][0]["file"]
        except (KeyError, IndexError):
            continue
        folder = album_folder(path)
        if not folder:
            continue
        rk = t["parentRatingKey"]
        by_folder.setdefault(folder, set()).add(rk)
        by_album.setdefault(rk, {"folders": set(), "titles": []})
        by_album[rk]["folders"].add(folder)
        by_album[rk]["titles"].append((t.get("parentIndex") or 1, (t.get("title") or "").strip().lower()))
        info[rk] = (t.get("grandparentTitle", ""), t.get("parentTitle", ""))
    out = []
    for folder, rks in sorted(by_folder.items()):
        if len(rks) > 1:
            keys = sorted(rks, key=int)
            out.append(("plex:split", folder[0], folder[1],
                        f"{len(keys)} Plex albums for one folder: ratingKeys {', '.join(keys)} "
                        f"(merge: PUT /library/metadata/{keys[0]}/merge?ids={','.join(keys[1:])})"))
    for rk, a in sorted(by_album.items(), key=lambda kv: int(kv[0])):
        artist, title = info[rk]
        if len(a["folders"]) > 1:
            out.append(("plex:mixed", artist, title,
                        f"ratingKey {rk} holds tracks from {len(a['folders'])} folders: "
                        + "; ".join("/".join(f) for f in sorted(a["folders"]))))
        discs = {}
        for disc, name in a["titles"]:
            discs.setdefault(disc, []).append(name)
        if len(discs) >= 2:
            lists = sorted(discs.values(), key=len)
            if len(lists[0]) >= 3 and any(sorted(lists[i]) == sorted(lists[j])
                                          for i in range(len(lists)) for j in range(i + 1, len(lists))):
                out.append(("plex:repeat", artist, title,
                            f"ratingKey {rk}: two discs hold the same {len(lists[0])} song titles (same audio twice?)"))
    by_name = {}
    for rk, (artist, title) in info.items():
        by_name.setdefault((artist, title), []).append(rk)
    for (artist, title), rks in sorted(by_name.items()):
        folders = {f for rk in rks for f in by_album[rk]["folders"]}
        if len(rks) > 1 and len(folders) > 1 and f"{artist} | {title}".lower() not in known:
            out.append(("plex:duplicate", artist, title,
                        f"{len(rks)} Plex albums from different folders: "
                        + "; ".join("/".join(f) for f in sorted(folders))
                        + " (if these are different albums, add the line to music-known-duplicates.txt)"))
    return out


def owned_key(title):
    t = re.sub(r"[‘’ʼ`´']", "", (title or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\((?:remaster(?:ed)?[^)]*)\)", "", t)).strip()


def missing_reasons(album, artist_albums, missing, owned_elsewhere, attempts, queued):
    """Reason per missing track. missing: [track dicts]; owned_elsewhere: {owned_key: album title};
    attempts: {track title lower: (failures, successes, last error)}; queued: album is in the queue."""
    skips = skips_owned_titles(album, artist_albums)
    out = []
    for t in missing:
        title = t.get("title", "")
        k = owned_key(title)
        fails, wins, err = attempts.get(title.lower(), (0, 0, ""))
        if queued:
            why = "queued in lidarr-downloader"
        elif k in owned_elsewhere and skips:
            why = f"skipped on purpose: owned on '{owned_elsewhere[k]}'"
        elif wins:
            why = "downloaded before, file since removed (audit/ban?)"
        elif fails:
            why = f"downloader failed {fails}x" + (f": {err[:80]}" if err else "")
        else:
            why = "never tried by lidarr-downloader"
        out.append((t.get("mediumNumber", 1), t.get("absoluteTrackNumber", 0), title, why))
    return out


def edition_hint(album):
    """A hint when another release's track count equals the files we have and the monitored one is bigger."""
    stats = album.get("statistics") or {}
    have, total = stats.get("trackFileCount", 0), stats.get("trackCount", 0)
    mon = next((r for r in album.get("releases", []) if r.get("monitored")), None)
    if not mon or not have or total <= have:
        return ""
    fits = [r for r in album.get("releases", []) if r.get("trackCount") == have and not r.get("monitored")]
    if not fits:
        return ""
    r = fits[0]
    return (f"monitored edition '{mon.get('title')}' {mon.get('format')} {mon.get('country')} has {total} tracks; "
            f"{len(fits)} edition(s) have exactly the {have} you own, e.g. release {r['id']} "
            f"{r.get('format')} {r.get('country')}")


# ---------- I/O ----------

def _get(url, headers=None):
    req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    return json.load(urllib.request.urlopen(req, timeout=120))


def load_known(path=KNOWN_DUPLICATES):
    try:
        return frozenset(l.strip().lower() for l in open(path, encoding="utf-8")
                         if l.strip() and not l.startswith("#"))
    except FileNotFoundError:
        return frozenset()


def run(lidarr_get, log=print):
    """All checks. lidarr_get(path) -> parsed JSON. Returns [(check, artist, album, detail)]."""
    rows = []
    log("checks: reading Plex music tracks")
    tracks = _get(f"{PLEX}/library/sections/{PLEX_MUSIC_SECTION}/all?type=10")["MediaContainer"].get("Metadata", [])
    rows += plex_findings(tracks, load_known())

    log("checks: reading Lidarr albums")
    albums = lidarr_get("/album")
    partial = [a for a in albums if a.get("monitored")
               and 0 < (a.get("statistics") or {}).get("trackFileCount", 0) < (a.get("statistics") or {}).get("trackCount", 0)]
    by_artist = {}
    for a in albums:
        by_artist.setdefault(a["artistId"], []).append(a)
    db = sqlite3.connect(f"file:{YTDL_DB}?mode=ro", uri=True)
    queued = {r[0] for r in db.execute("SELECT album_id FROM download_queue")}
    owned_cache = {}
    for a in partial:
        aid, artist = a["artistId"], a["artist"]["artistName"]
        if aid not in owned_cache:
            titles = {x["id"]: x["title"] for x in by_artist[aid]}
            owned_cache[aid] = [(owned_key(t["title"]), t["albumId"], titles.get(t["albumId"], "?"))
                                for t in lidarr_get(f"/track?artistId={aid}") if t.get("hasFile")]
        owned = {k: title for k, alb, title in owned_cache[aid] if alb != a["id"] and k}
        missing = [t for t in lidarr_get(f"/track?albumId={a['id']}") if not t.get("hasFile")]
        attempts = {}
        for title, ok, err in db.execute(
                "SELECT track_title, success, error_message FROM track_downloads WHERE album_id=? ORDER BY id",
                (a["id"],)):
            f, w, _ = attempts.get(title.lower(), (0, 0, ""))
            attempts[title.lower()] = (f + (not ok), w + bool(ok), err or "")
        reasons = missing_reasons(a, by_artist[aid], missing, owned, attempts, a["id"] in queued)
        stats = a["statistics"]
        hint = edition_hint(a)
        summary = "; ".join(f"{d}-{n:02d} {t}: {why}" for d, n, t, why in sorted(reasons))
        rows.append(("lidarr:incomplete", artist, a["title"],
                     f"{stats['trackFileCount']}/{stats['trackCount']} files. "
                     + (f"EDITION? {hint}. " if hint else "") + summary))
    return rows
