#!/usr/bin/env python3
"""Add a verified MusicBrainz release to Lidarr and import the files we have.

"mb_seed.py verify" queues the album; cron runs this hourly (under flock). For
each entry it waits until Lidarr's metadata has the release group.

Adding an album makes Lidarr scan the artist folder, which links and retags
files by itself. So every file is first checked against the MusicBrainz release
that was verified (count, track number, title, length); if that fails, nothing
is added. Then only that album is added, the scan is awaited, and what Lidarr
linked is checked; files it left are imported only on a clean match. Anything
else posts one Discord note and holds the entry. The job never deletes or
replaces a file.

  mb_lidarr_import.py               one pass over the queue
  mb_lidarr_import.py --dry-run     only say what it would do
  mb_lidarr_import.py --retry RGID  release a held entry for the next pass

Queue: ~/.local/state/mb-lidarr-queue.json (MB_QUEUE_FILE overrides).
Off switch: touch ~/.local/state/mb-lidarr-import.PAUSE
"""
import argparse
import datetime
import difflib
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

import mb_seed
from ytm_album_import import plex_scan

LIDARR_ROOT = "/data/music"  # mb_seed.MUSIC_ROOT as Lidarr sees it
PAUSE_FILE = os.path.expanduser("~/.local/state/mb-lidarr-import.PAUSE")
WEBHOOK_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "lidarr-ytdl-audit.env")  # gitignored
# What Lidarr would treat as a track. All of them must be accounted for.
AUDIO_SUFFIXES = mb_seed.AUDIO_SUFFIXES | {".ape", ".wv", ".aif", ".mp2",
                                           ".m4b", ".dsf", ".dff", ".oga"}
TOLERANCE = 3.0  # seconds between a file and its track
WAIT_NOTE_AFTER = datetime.timedelta(hours=48)
POLLS, POLL_SECONDS = 60, 5
QUIET_POLLS = 6  # the folder scan is queued only after the refresh ends
SIMILAR = 0.8  # how alike a tag and a track title must be, if not equal
RUNNING = ("queued", "started")


class Hold(Exception):
    """A person has to look. Nothing more is tried until --retry."""


class Later(Exception):
    """Not possible yet; try again next run."""


def log(message):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)


def discord(message):
    """Post to the webhook. Raises OSError if it could not be sent."""
    url = None
    try:
        with open(WEBHOOK_ENV) as env:
            for line in env:
                if line.startswith("DISCORD_WEBHOOK_URL="):
                    url = line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    if not url:
        log(f"no webhook, not posting: {message}")
        return
    body = {"content": message[:1900], "allowed_mentions": {"parse": []}}
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 # Discord refuses urllib's default user agent.
                 "User-Agent": "mb-lidarr-import/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()


class Lidarr:
    def __init__(self):
        self.key = None

    def call(self, path, params=None, body=None):
        """GET, or POST if there is a body."""
        if self.key is None:
            self.key = mb_seed.lidarr_key()
        url = mb_seed.LIDARR_API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, data=None if body is None else json.dumps(body).encode(),
            headers={"X-Api-Key": self.key,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)


def probe(path):
    """(tags, seconds or None) as ffprobe tells them."""
    try:
        tags, length = mb_seed.probe(path)
    except (subprocess.CalledProcessError, ValueError):
        return {}, None
    return tags, length and length / 1000


def audio_files(folder):
    """Names of the audio files in the folder (relative to the library)."""
    root = mb_seed.MUSIC_ROOT
    # An unmounted share looks like every folder vanished: that is not a hold.
    if not os.path.isdir(root) or not os.listdir(root):
        raise Later(f"{root} is missing or empty (not mounted?)")
    try:
        if mb_seed.library_folder(folder) != folder:
            raise ValueError(f"folder {folder!r} is not in its plain form")
    except ValueError as error:
        raise Hold(str(error)) from None

    def fail(error):
        raise error
    top = os.path.join(root, folder)
    names = []
    for where, _, files in os.walk(top, onerror=fail):
        audio = [f for f in files
                 if os.path.splitext(f)[1].lower() in AUDIO_SUFFIXES]
        if audio and where != top:
            raise Hold("there are audio files in a subfolder (multi-disc "
                       "albums and extras are not handled)")
        names += audio
    if not names:
        raise Hold("there are no audio files in the folder")
    return sorted(names)


def titles(title):
    return {mb_seed.normalise(title),
            mb_seed.normalise(mb_seed.main_title(title))}


def same_song(ours, theirs, others):
    """Do a tag and a track title name the same song?"""
    if titles(ours) & titles(theirs):
        return True
    if any(titles(ours) & titles(other) for other in others):
        return False  # it is the name of another track
    return any(re.findall(r"\d+", a) == re.findall(r"\d+", b)
               and difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR
               for a in titles(ours) for b in titles(theirs))


def fail_if(problems):
    if problems:
        more = len(problems) - 5
        raise Hold("; ".join(problems[:5])
                   + (f"; and {more} more" if more > 0 else ""))


def plan_files(folder, names, release):
    """{file name: track position}, each file checked against the release.

    release: the verified release as MusicBrainz gives it.
    """
    media = release["media"]
    if len(media) != 1:
        raise Hold("the release has more than one disc; that is not handled")
    tracks = media[0]["tracks"]
    if len(tracks) != len(names):
        raise Hold(f"{len(names)} files but the release has {len(tracks)} "
                   "tracks")
    files = {name: probe(os.path.join(mb_seed.MUSIC_ROOT, folder, name))
             for name in names}
    numbers = {name: mb_seed.leading_int(tags.get("track"))
               for name, (tags, _) in files.items()}
    numbered = None not in numbers.values()
    plan, problems = {}, []
    for name, (tags, seconds) in files.items():
        title = tags.get("title")
        if not title:
            problems.append(f"{name}: no title tag to match")
            continue
        if numbered:
            fits = [t for t in tracks if t["position"] == numbers[name]
                    and same_song(title, t["title"],
                                  [o["title"] for o in tracks if o is not t])]
        else:
            fits = [t for t in tracks
                    if mb_seed.normalise(title)
                    == mb_seed.normalise(t["title"])]
        if len(fits) != 1 or fits[0]["position"] in plan.values():
            problems.append(f"{name}: track number or title does not match "
                            "one track of the release")
            continue
        plan[name] = fits[0]["position"]
        length = fits[0].get("length") or (fits[0].get("recording") or {}).get("length")
        if seconds is None or not length:
            problems.append(f"{name}: duration unknown, cannot compare")
        elif abs(seconds - length / 1000) > TOLERANCE:
            problems.append(f"{name}: length differs from the track by "
                            f"{abs(seconds - length / 1000):.1f}s")
    fail_if(problems)
    return plan


def require_release(releases, wanted):
    """The Lidarr release that is the verified one, or Hold."""
    for release in releases or []:
        if release.get("foreignReleaseId") == wanted:
            return release
    raise Hold("Lidarr's copy of this album does not use the release you "
               "verified")


def check_linked(folder, plan, tracks, files):
    """What is wrong with the files Lidarr has linked, as a list."""
    by_id = {f["id"]: f for f in files}
    top = f"{LIDARR_ROOT}/{folder}/"
    problems = []
    for track in sorted(tracks, key=lambda t: t["absoluteTrackNumber"]):
        if not track.get("hasFile"):
            continue
        number = track["absoluteTrackNumber"]
        file = by_id.get(track.get("trackFileId"))
        if not file or not file["path"].startswith(LIDARR_ROOT + "/"):
            problems.append(f"track {number}: its file cannot be checked")
            continue
        name = os.path.basename(file["path"])
        seconds = probe(mb_seed.MUSIC_ROOT + file["path"][len(LIDARR_ROOT):])[1]
        if file["path"] == top + name and plan.get(name, number) != number:
            problems.append(f"track {number}: Lidarr linked {name!r}, which "
                            f"is track {plan[name]}")
        elif seconds is None or not track.get("duration"):
            problems.append(f"track {number}: duration unknown")
        elif abs(seconds - track["duration"] / 1000) > TOLERANCE:
            problems.append(f"track {number}: the linked file's length "
                            "differs")
    return problems


def check_not_linked(lidarr, artists, artist, folder, names, album=None):
    """Hold if Lidarr tracks any of these files for another album."""
    top = f"{LIDARR_ROOT}/{folder}"
    ours = {f"{top}/{name}" for name in names}
    # Files are tracked under the artist whose folder holds them.
    ids = {artist["id"]}
    for other in artists:
        path = (other.get("path") or "").rstrip("/")
        if path and f"{top}/".startswith(path + "/"):
            ids.add(other["id"])
        elif path.startswith(top + "/"):
            ids.add(other["id"])
    for artist_id in sorted(ids):
        linked = lidarr.call("trackfile", {"artistId": artist_id})
        taken = sorted(ours & {f["path"] for f in linked
                               if not album or f["albumId"] != album["id"]})
        if taken:
            raise Hold(f"{len(taken)} of the files are already linked in "
                       f"Lidarr, e.g. {os.path.basename(taken[0])!r}")


def check_preview(lidarr, items, album, artist, folder, names, plan, wanted):
    """The files to import, or Hold saying why the match is not clean.

    names: the files Lidarr has not linked yet.
    """
    paths = {f"{LIDARR_ROOT}/{folder}/{name}" for name in names}
    if len(items) != len(names) or {i["path"] for i in items} != paths:
        raise Hold(f"Lidarr's import preview lists {len(items)} files that "
                   f"are not the {len(names)} to import")
    items = sorted(items, key=lambda i: i["path"])
    problems = []
    for item in items:
        name = os.path.basename(item["path"])
        matched = item.get("album") or {}
        tracks = item.get("tracks") or []
        rejected = [r.get("reason") for r in item.get("rejections") or []]
        if rejected:
            problems.append(f"{name}: rejected: {'; '.join(map(str, rejected))}")
        elif matched and matched.get("id") != album["id"]:
            problems.append(f"{name}: matched to another album "
                            f"({matched.get('title')!r})")
        elif (len(tracks) != 1 or not matched
              or (item.get("artist") or {}).get("id") != artist["id"]
              or not item.get("albumReleaseId") or not item.get("quality")):
            problems.append(f"{name}: not matched to exactly one track")
    fail_if(problems)
    ids = [i["tracks"][0]["id"] for i in items]
    releases = {i["albumReleaseId"] for i in items}
    if len(set(ids)) != len(ids):
        raise Hold("two files are matched to the same track")
    if len(releases) != 1:
        raise Hold("the files are matched to more than one release of the "
                   "album")
    release = releases.pop()
    if require_release(album.get("releases"), wanted)["id"] != release:
        raise Hold("the files are matched to a release other than the "
                   "release you verified")
    tracks = {t["id"]: t for t in lidarr.call(
        "track", {"albumReleaseId": release})}
    free = {key for key, t in tracks.items() if not t.get("hasFile")}
    if set(ids) != free:
        raise Hold(f"{len(names)} files to import, but the release has "
                   f"{len(free)} tracks without a file and they do not match")
    for item in items:
        name = os.path.basename(item["path"])
        track = tracks[item["tracks"][0]["id"]]
        seconds = probe(os.path.join(mb_seed.MUSIC_ROOT, folder, name))[1]
        if track.get("absoluteTrackNumber") != plan.get(name):
            problems.append(f"{name}: Lidarr matched it to track "
                            f"{track.get('absoluteTrackNumber')}, it is track "
                            f"{plan.get(name)}")
        elif seconds is None or not track.get("duration"):
            problems.append(f"{name}: duration unknown, cannot compare")
        elif abs(seconds - track["duration"] / 1000) > TOLERANCE:
            problems.append(f"{name}: length differs from the track by "
                            f"{abs(seconds - track['duration'] / 1000):.1f}s")
    fail_if(problems)
    return [{"path": i["path"], "artistId": artist["id"],
             "albumId": album["id"], "albumReleaseId": i["albumReleaseId"],
             "trackIds": [i["tracks"][0]["id"]], "quality": i["quality"],
             "indexerFlags": i.get("indexerFlags", 0),
             "disableReleaseSwitching": False} for i in items]


class Job:
    def __init__(self, entry, dry_run):
        self.entry = dict(entry)
        self.rgid = entry["release_group"]
        self.dry_run = dry_run
        self.lidarr = Lidarr()
        self.artist = None  # the album's artist in Lidarr, once looked up

    # The queue. Only this entry is touched, and not if it was queued anew.

    def _change(self, change):
        def apply(queue):
            current = queue.get(self.rgid)
            if current and current["queued"] == self.entry["queued"]:
                change(queue)
        if not self.dry_run:
            mb_seed.update_queue(apply)

    def save(self, **fields):
        """Set fields on the entry; None removes one."""
        def set_on(entry):
            for key, value in fields.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
        set_on(self.entry)
        self._change(lambda queue: set_on(queue[self.rgid]))

    def remove(self):
        self._change(lambda queue: queue.pop(self.rgid))

    def name(self):
        return f"**{self.entry['title']}** (`{self.entry['folder']}`)"

    def send_unsent(self):
        if self.entry.get("unsent") and not self.dry_run:
            discord(self.entry["unsent"])
            self.save(unsent=None)

    # The steps.

    def lidarr_state(self):
        """(a sentence on what Lidarr has now, is the album incomplete there)."""
        try:
            album = self.artist and self.find_album(self.artist)
            if album:
                have = len(self.lidarr.call("trackfile",
                                            {"albumId": album["id"]}))
                total = len(self.lidarr.call("track",
                                             {"albumId": album["id"]}))
                return (f"Lidarr has {have} of {total} track files for this "
                        "album.", have < total or not total)
        except (OSError, ValueError, KeyError, TypeError,
                subprocess.SubprocessError):
            return "I could not ask Lidarr what it has.", False
        return "The album is not in Lidarr.", False

    def hold(self, reason):
        if self.dry_run:
            log(f"{self.entry['title']}: would hold: {reason}")
            return
        log(f"{self.entry['title']}: held: {reason}")
        state, incomplete = self.lidarr_state()
        added = ""
        if self.entry.get("added") and incomplete:
            added = (" I added the album to Lidarr and left it there, "
                     "monitored, so Lidarr or the YouTube fallback may try to "
                     "download it.")
        self.save(held=reason, importing=None, command=None, unsent=(
            f"⚠️ MusicBrainz import held: {self.name()}\n{reason}\n{state}"
            f"{added}\nAfter fixing it: "
            f"`scripts/mb_lidarr_import.py --retry {self.rgid}`"))
        self.send_unsent()

    def wait(self, reason):
        log(f"{self.entry['title']}: waiting: {reason}")
        age = (mb_seed.utc_now()
               - datetime.datetime.fromisoformat(self.entry["queued"]))
        if (self.dry_run or age < WAIT_NOTE_AFTER
                or self.entry.get("waiting_noted")):
            return
        self.save(waiting_noted=True, unsent=(
            f"⏳ MusicBrainz import still waiting after 48h: {self.name()}\n"
            f"{reason}\nIt keeps trying. "
            f"<https://musicbrainz.org/release-group/{self.rgid}>"))
        self.send_unsent()

    def find_album(self, artist):
        for album in self.lidarr.call("album", {"artistId": artist["id"]}):
            if album["foreignAlbumId"] == self.rgid:
                return album
        return None

    def run(self):
        try:
            self.send_unsent()
        except OSError as error:  # a late note must not stop the import
            if self.entry.get("done") or self.entry.get("held"):
                raise
            log(f"{self.entry['title']}: could not post yet: {error}")
        if self.entry.get("done"):  # imported; only the note was left
            if not self.dry_run:
                self.remove()
            return
        if self.entry.get("held"):
            log(f"{self.entry['title']}: held: {self.entry['held']}")
            return
        try:
            self.process()
        except Hold as reason:
            self.hold(str(reason))
        except Later as reason:
            self.wait(str(reason))

    def process(self, just_added=False):
        found = [a for a in self.lidarr.call(
            "album/lookup", {"term": f"lidarr:{self.rgid}"})
            if a.get("foreignAlbumId") == self.rgid]
        if not found:
            raise Later("Lidarr's metadata does not have the release group yet")
        artists = self.lidarr.call("artist")
        wanted = found[0]["artist"]["foreignArtistId"]
        artist = self.artist = next((a for a in artists
                                     if a["foreignArtistId"] == wanted), None)
        album = artist and self.find_album(artist)
        folder = self.entry["folder"]
        added = self.entry.get("added")
        have = 0
        if album:
            # The status first, so the files read next include its result.
            status = self.earlier_import()
            if status in RUNNING:
                log(f"{self.entry['title']}: the import is still running")
                return
            if added and self.scan_running():
                raise Later("Lidarr is still scanning after the album was "
                            "added")
            files = self.lidarr.call("trackfile", {"albumId": album["id"]})
            tracks = self.lidarr.call("track", {"albumId": album["id"]})
            have = len(files)
            ours = added or self.entry.get("importing")
            if tracks and have >= len(tracks):
                if ours:
                    self.verify(album, tracks, files)
                else:
                    log(f"{self.entry['title']}: already imported")
                    self.remove()
                return
            if status:
                raise Hold(f"the import command {status} and Lidarr has "
                           f"{have} of {len(tracks)} track files")
            if have and not added:
                raise Hold(f"the album already has {have} of {len(tracks)} "
                           "track files in Lidarr; a partial album is left "
                           "alone")
            if have:
                fail_if(check_linked(folder, self.entry.get("plan", {}),
                                     tracks, files))

        names = audio_files(folder)
        if not artist:
            raise Hold("the album's artist is not in Lidarr; add the artist "
                       "first")
        check_not_linked(self.lidarr, artists, artist, folder, names, album)
        plan = self.entry.get("plan", {})
        # Once Lidarr has retagged the files, the first check is the truth.
        if not album or set(plan) != set(names):
            release = mb_seed.mb_release_details(self.entry["release"])
            if release is None:
                raise Later("could not read the release from MusicBrainz")
            plan = plan_files(folder, names, release)
            self.save(plan=plan)

        if not album and just_added:
            raise Later("Lidarr does not list the album it was just given")
        if not album:
            self.check_default_release(found[0])
            if self.dry_run:
                log(f"{self.entry['title']}: would add the album with "
                    f"{len(names)} files checked")
                return
            self.add(found[0], artist)
            self.process(just_added=True)  # see what the scan did
            return
        if not tracks:
            raise Later("Lidarr has not loaded the album's tracks yet")

        linked = {f["path"] for f in files}
        top = f"{LIDARR_ROOT}/{folder}"
        left = [n for n in names if f"{top}/{n}" not in linked]
        if have + len(left) != len(tracks):
            raise Hold(f"the album has {len(tracks)} tracks, Lidarr has {have} "
                       f"files and {len(left)} are left in the folder")
        items = self.lidarr.call("manualimport", {
            "folder": top, "artistId": artist["id"],
            "filterExistingFiles": "false", "replaceExistingFiles": "false"})
        files = check_preview(
            self.lidarr, [i for i in items if i["path"] not in linked], album,
            artist, folder, left, plan, self.entry["release"])
        if self.dry_run:
            log(f"{self.entry['title']}: would import {len(files)} files")
            return
        self.import_files(album, files)

    def check_default_release(self, found):
        """Lidarr picks the edition of a new album itself: is it ours?"""
        try:
            ours = require_release(found.get("releases"),
                                   self.entry["release"])
        except Hold as missing:  # its metadata may only be behind
            raise Later(str(missing)) from None
        if not ours.get("monitored"):
            raise Hold("Lidarr would use another edition by default; add it "
                       "by hand, choosing the release you verified")

    def verify(self, album, tracks, files):
        """Every track has a file: is it the right one? Then finish."""
        folder = self.entry["folder"]
        monitored = [r for r in album.get("releases") or [] if r["monitored"]]
        require_release(monitored, self.entry["release"])
        problems = check_linked(folder, self.entry.get("plan", {}), tracks,
                                files)
        linked = {f["path"] for f in files}
        top = os.path.join(mb_seed.MUSIC_ROOT, folder)
        loose = [name for _, _, found in os.walk(top) for name in found
                 if os.path.splitext(name)[1].lower() in AUDIO_SUFFIXES
                 and f"{LIDARR_ROOT}/{folder}/{name}" not in linked]
        if loose:
            problems.append(f"{len(loose)} files in the folder are not linked "
                            "to the album")
        fail_if(problems)
        self.finish(files)

    def scan_running(self):
        return any(
            ("Refresh" in c.get("name", "") or "Rescan" in c.get("name", ""))
            and c.get("name") != "RefreshMonitoredDownloads"
            and c.get("status") in RUNNING
            for c in self.lidarr.call("command"))

    def add(self, found, artist):
        log(f"{self.entry['title']}: adding the album to Lidarr")
        self.save(added=True)  # first, so that a crash cannot forget it
        # Lidarr ignores releases[].monitored here (see check_default_release);
        # anyReleaseOk only stops it switching editions afterwards.
        body = {**found, "artist": artist, "artistId": artist["id"],
                "monitored": True, "anyReleaseOk": False,
                "addOptions": {"searchForNewAlbum": False}}
        try:
            album = self.lidarr.call("album", body=body)
        except urllib.error.HTTPError as error:
            if 400 <= error.code < 500:
                self.save(added=None)
                raise Hold(f"Lidarr refused to add the album (HTTP "
                           f"{error.code})") from None
            raise
        quiet = 0
        for _ in range(POLLS):
            time.sleep(POLL_SECONDS)
            busy = (self.scan_running() or not self.lidarr.call(
                "track", {"albumId": album["id"]}))
            quiet = 0 if busy else quiet + 1
            if quiet == QUIET_POLLS:
                return
        raise Later("Lidarr is still busy after adding the album")

    def earlier_import(self):
        """The state of an import we started and lost sight of, else None."""
        if not self.entry.get("importing"):
            return None
        if self.entry.get("command"):
            try:
                command = self.lidarr.call(f"command/{self.entry['command']}")
            except urllib.error.HTTPError as error:
                if error.code == 404:  # forgotten; the files tell the rest
                    return None
                raise
            return command["status"]
        # We died before learning its id.
        return next((c["status"] for c in self.lidarr.call("command")
                     if c.get("name") == "ManualImport"
                     and c["status"] in RUNNING), None)

    def import_files(self, album, files):
        log(f"{self.entry['title']}: importing {len(files)} files")
        self.save(importing=True, command=None)
        try:
            command = self.lidarr.call("command", body={
                "name": "ManualImport", "importMode": "move",
                "replaceExistingFiles": False, "files": files})
        except urllib.error.HTTPError as error:
            if 400 <= error.code < 500:
                raise Hold(f"Lidarr refused the import (HTTP "
                           f"{error.code})") from None
            raise
        self.save(command=command["id"])
        for _ in range(POLLS):
            time.sleep(POLL_SECONDS)
            status = self.lidarr.call(f"command/{command['id']}")["status"]
            if status not in RUNNING:
                break
        else:
            log(f"{self.entry['title']}: the import is still running")
            return
        # Read after the final status, so that its result is included.
        linked = self.lidarr.call("trackfile", {"albumId": album["id"]})
        tracks = self.lidarr.call("track", {"albumId": album["id"]})
        if len(linked) != len(tracks):
            raise Hold(f"the import command {status} and Lidarr has "
                       f"{len(linked)} of {len(tracks)} track files")
        album = next(a for a in self.lidarr.call(
            "album", {"artistId": files[0]["artistId"]})
            if a["id"] == album["id"])  # the import may switch the release
        self.verify(album, tracks, linked)

    def finish(self, files):
        """Plex scan, save the note, post it, dequeue."""
        count = len(files)
        if self.dry_run:
            log(f"{self.entry['title']}: imported; would scan Plex and say so")
            return
        folder = self.entry["folder"]
        folders = set()
        for file in files:
            path = os.path.dirname(file["path"])
            if path.startswith(LIDARR_ROOT + "/"):
                folders.add(path[len(LIDARR_ROOT) + 1:])
        # If the rename emptied the old folder, its parent has to be scanned.
        if os.path.isdir(os.path.join(mb_seed.MUSIC_ROOT, folder)):
            folders.add(folder)
        else:
            folders.add(os.path.dirname(folder))
        failed = []
        for path in sorted(folders):
            try:
                answer = plex_scan(path)
            except (OSError, subprocess.SubprocessError) as error:
                answer = str(error)
            if answer != "200":
                log(f"plex scan of {path}: {answer}")
                failed.append(path)
        plex = ("Plex scan asked for." if not failed else
                "The Plex scan failed; Plex's own scan will pick it up.")
        log(f"{self.entry['title']}: imported {count} tracks")
        self.save(done=True, unsent=(
            f"✅ MusicBrainz import: {self.name()}: imported {count} "
            f"tracks into Lidarr. {plex}"))
        self.send_unsent()
        self.remove()


def report_corrupt(error, dry_run):
    """Say it once; the file is left for a person."""
    log(f"queue unreadable, nothing done: {error}")
    marker = f"{mb_seed.queue_path()}.corrupt-noted"
    if dry_run or os.path.exists(marker):
        return
    try:
        discord(f"⚠️ MusicBrainz import: the queue file "
                f"`{mb_seed.queue_path().name}` is unreadable, so nothing is "
                "being imported. It has not been changed.")
        with open(marker, "w"):
            pass
    except OSError as failure:
        log(f"could not report it: {failure}")


def retry(rgid, dry_run):
    queue = mb_seed.read_queue()
    if rgid not in queue:
        log(f"{rgid} is not in the queue")
        return 1
    if dry_run:
        log(f"would release {rgid}")
        return 0

    def release(queue):
        for key in ("held", "unsent"):
            queue.get(rgid, {}).pop(key, None)
    mb_seed.update_queue(release)
    log(f"released {rgid}; the next run tries it")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true",
                        help="change nothing in Lidarr, the queue or Discord")
    parser.add_argument("--retry", metavar="RELEASE_GROUP_ID")
    args = parser.parse_args(argv)
    if not args.retry and os.path.exists(PAUSE_FILE):
        log(f"paused ({PAUSE_FILE} exists)")
        if not args.dry_run:
            return 0
    try:
        if args.retry:
            return retry(args.retry, args.dry_run)
        queue = mb_seed.read_queue()
    except ValueError as error:
        report_corrupt(error, args.dry_run)
        return 1
    if not args.dry_run and os.path.exists(
            marker := f"{mb_seed.queue_path()}.corrupt-noted"):
        os.unlink(marker)

    for entry in queue.values():
        try:
            Job(entry, args.dry_run).run()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            # Lidarr, Discord or the network: leave it queued, say nothing.
            log(f"{entry['title']}: will retry: {error}")
        except Exception:
            log(f"{entry['title']}: unexpected error, left queued")
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    sys.exit(main())
