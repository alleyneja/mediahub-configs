"""Tests for the Lidarr add-and-import job and its queue.

Lidarr, Discord, ffprobe, docker and the Plex scan are all faked, and every path
is in a temporary folder.
"""
import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mb_lidarr_import as job
import mb_seed
import ytm_album_import

RG = "11111111-1111-4111-8111-111111111111"
RG2 = "22222222-2222-4222-8222-222222222222"
RELEASE = "33333333-3333-4333-8333-333333333333"
ARTIST_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
FOLDER = "Various Artists/Parang Lime (2010)"
WEBHOOK = "https://discord.invalid/hook"


def ago(**delta):
    now = datetime.datetime.now(datetime.timezone.utc)
    return (now - datetime.timedelta(**delta)).isoformat()


def entry(rgid=RG, **changes):
    return {"release": RELEASE, "release_group": rgid, "folder": FOLDER,
            "title": "Parang Lime", "queued": ago(hours=1), **changes}


class FakeLidarr:
    """Enough of Lidarr: one artist, one album, three tracks, three files."""

    def __init__(self, names, folder):
        self.names, self.folder = names, folder
        self.rescan = 0        # how many files the scan after an add links
        self.rescan_polls = 2  # how long that scan shows as running
        self.scanning = 0
        self.releases = [{"id": 70, "foreignReleaseId": RELEASE,
                          "monitored": True, "trackCount": len(names),
                          "mediumCount": 1}]
        self.artists = [{"id": 5, "foreignArtistId": ARTIST_MBID,
                         "path": "/data/music/Various Artists"}]
        self.found = True   # does the metadata server have the release group?
        self.album = None   # the album once added
        self.tracks = [{"id": 100 + i, "duration": 200000, "hasFile": False,
                        "title": f"Song {i + 1}", "absoluteTrackNumber": i + 1}
                       for i in range(len(names))]
        self.trackfiles = []
        self.posts = []
        self.command_status = "completed"
        self.command_links = True
        self.fail = None    # (path prefix, exception)
        self.tweak = lambda items: items

    def preview(self):
        return self.tweak([
            {"path": f"/data/music/{FOLDER}/{name}", "artist": {"id": 5},
             "album": {"id": 7}, "albumReleaseId": 70,
             "tracks": [dict(self.tracks[i])], "quality": {"q": 1},
             "rejections": []} for i, name in enumerate(self.names)])

    def statistics(self):
        return {"trackFileCount": sum(t["hasFile"] for t in self.tracks),
                "totalTrackCount": len(self.tracks)}

    def add_album(self, releases=None):
        self.album = {"id": 7, "foreignAlbumId": RG, "title": "Parang Lime",
                      "releases": releases or self.releases}

    def link(self, index, name, track=None):
        track = self.tracks[index if track is None else track]
        track.update(hasFile=True, trackFileId=500 + len(self.trackfiles))
        self.trackfiles.append(
            {"id": track["trackFileId"], "path": f"/data/music/{FOLDER}/{name}",
             "albumId": 7, "artistId": 5})

    def link_all(self):
        """As a manual import does: every file moved to a new name."""
        for i in range(len(self.tracks)):
            old = self.folder / self.names[i] if i < len(self.names) else None
            if old and old.exists():
                old.rename(self.folder / f"new{i}.m4a")
            else:
                (self.folder / f"new{i}.m4a").touch()
            self.link(i, f"new{i}.m4a")

    def import_files(self, files):
        for sent in files:
            name = sent["path"].rsplit("/", 1)[1]
            index = [t["id"] for t in self.tracks].index(sent["trackIds"][0])
            (self.folder / name).rename(self.folder / f"new{index}.m4a")
            self.link(index, f"new{index}.m4a")

    def scan_commands(self):
        if not self.scanning:
            return []
        self.scanning -= 1
        if not self.scanning:  # it finishes: files are linked where they are
            for i in range(self.rescan):
                self.link(i, self.names[i])
        return [{"name": "RescanFolders", "status": "started"}]

    def handle(self, method, path, query, body):
        if self.fail and path.startswith(self.fail[0]):
            raise self.fail[1]
        if method == "POST":
            self.posts.append((path, body))
            if path == "album":
                most = max(self.releases, key=lambda r: r["trackCount"])
                self.add_album([{**r, "monitored": r is most}
                                for r in self.releases])
                self.scanning = self.rescan_polls
                return self.album
            if path == "command":
                if self.command_links:
                    self.import_files(body["files"])
                return {"id": 900}
        if path == "artist":
            return self.artists
        if path == "album/lookup":
            if not self.found:
                return []
            return [{"foreignAlbumId": RG, "title": "Parang Lime",
                     "artist": {"foreignArtistId": ARTIST_MBID},
                     "anyReleaseOk": True, "releases": self.releases}]
        if path == "album":
            return ([{**self.album, "statistics": self.statistics()}]
                    if self.album else [])
        if path == "track":
            return self.tracks
        if path == "trackfile":
            if "albumId" in query:
                return [f for f in self.trackfiles
                        if str(f["albumId"]) == query["albumId"]]
            return [f for f in self.trackfiles
                    if str(f["artistId"]) == query["artistId"]]
        if path == "command":
            return self.scan_commands()
        if path == "manualimport":
            return self.preview()
        if path == "command/900":
            return {"status": self.command_status}
        raise AssertionError(f"unexpected {method} {path}")


class JobCase(unittest.TestCase):
    NAMES = ["01.m4a", "02.m4a", "03.m4a"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.music = self.tmp / "music"
        self.folder = self.music / FOLDER
        self.folder.mkdir(parents=True)
        for name in [*self.NAMES, "cover.jpg"]:
            (self.folder / name).touch()
        self.queue = self.tmp / "state" / "queue.json"
        self.pause = self.tmp / "state" / "PAUSE"
        webhook = self.tmp / "webhook.env"
        webhook.write_text(f"DISCORD_WEBHOOK_URL={WEBHOOK}\n")
        self.lidarr = FakeLidarr(list(self.NAMES), self.folder)
        self.release = {"media": [{"track-count": 3, "tracks": [
            {"position": n, "number": str(n), "title": f"Song {n}",
             "length": 200000} for n in (1, 2, 3)]}]}
        self.titles = {}
        self.notes, self.scans, self.durations = [], [], {}
        self.discord_down = False
        self.output = io.StringIO()
        for patch in (
                mock.patch.dict("os.environ",
                                {"MB_QUEUE_FILE": str(self.queue)}),
                mock.patch.object(mb_seed, "MUSIC_ROOT", str(self.music)),
                mock.patch.object(job, "PAUSE_FILE", str(self.pause)),
                mock.patch.object(job, "WEBHOOK_ENV", str(webhook)),
                mock.patch.object(job, "plex_scan", self.scan),
                mock.patch.object(mb_seed, "mb_release_details",
                                  lambda mbid: self.release),
                mock.patch("urllib.request.urlopen", self.urlopen),
                mock.patch("subprocess.run", self.run_command),
                mock.patch("time.sleep", lambda seconds: None)):
            patch.start()
            self.addCleanup(patch.stop)
        for stream in (contextlib.redirect_stdout(self.output),
                       contextlib.redirect_stderr(self.output)):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)

    def scan(self, folder):
        self.scans.append(folder)
        return "200"

    def run_command(self, cmd, **kwargs):
        if cmd[0] == "docker":
            out = "<Config><ApiKey>secretkey123</ApiKey></Config>"
        else:
            name = Path(cmd[-1]).name
            number = int(name[:2]) if name[:2].isdigit() else None
            tags = {} if number is None else {
                "track": f"{number}/3",
                "title": self.titles.get(name, f"Song {number}")}
            length = self.durations.get(name, "200.5")
            out = json.dumps({"format": {
                "tags": tags,
                **({} if length == "N/A" else {"duration": length})}})
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def urlopen(self, request, timeout=None):
        url = urllib.parse.urlsplit(request.full_url)
        body = json.loads(request.data) if request.data else None
        if request.full_url == WEBHOOK:
            if self.discord_down:
                raise urllib.error.URLError("down")
            self.notes.append(body["content"])
            return io.BytesIO(b"")
        self.assertEqual(url.netloc, "127.0.0.1:8686")
        result = self.lidarr.handle(
            request.get_method(), url.path.removeprefix("/api/v1/"),
            dict(urllib.parse.parse_qsl(url.query)), body)
        return io.BytesIO(json.dumps(result).encode())

    def put(self, *entries):
        self.queue.parent.mkdir(exist_ok=True)
        self.queue.write_text(json.dumps(
            {e["release_group"]: e for e in entries or [entry()]}))

    def queued(self):
        return json.loads(self.queue.read_text())

    def run_job(self, *argv):
        return job.main(list(argv))

    def posted(self):
        return [path for path, _ in self.lidarr.posts]


class ImportTest(JobCase):
    def test_adds_imports_scans_notes_and_dequeues(self):
        self.put()
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(self.posted(), ["album", "command"])
        album = self.lidarr.posts[0][1]
        self.assertEqual(album["artistId"], 5)
        self.assertIs(album["monitored"], True)
        self.assertEqual(album["addOptions"], {"searchForNewAlbum": False})
        command = self.lidarr.posts[1][1]
        self.assertEqual(command["name"], "ManualImport")
        self.assertIs(command["replaceExistingFiles"], False)
        self.assertEqual(sorted(f["trackIds"][0] for f in command["files"]),
                         [100, 101, 102])
        self.assertEqual(self.queued(), {})
        self.assertEqual(self.scans, [FOLDER])
        self.assertEqual(len(self.notes), 1)
        self.assertIn("imported 3 tracks", self.notes[0])
        self.assertNotIn("secretkey123", self.output.getvalue())

    def test_album_already_there_without_files_is_not_added_again(self):
        self.lidarr.add_album()
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["command"])
        self.assertEqual(self.queued(), {})

    def test_already_fully_imported_is_removed_quietly(self):
        self.lidarr.add_album()
        self.lidarr.link_all()
        self.put()
        self.run_job()
        self.assertEqual((self.posted(), self.notes, self.scans), ([], [], []))
        self.assertEqual(self.queued(), {})

    def test_empty_queue_touches_nothing(self):
        self.lidarr.fail = ("", AssertionError("called"))
        self.assertEqual(self.run_job(), 0)
        self.assertFalse(self.queue.parent.exists())


class WaitTest(JobCase):
    def test_waits_then_notes_once_after_48_hours(self):
        self.lidarr.found = False
        self.put()
        self.run_job()
        self.assertEqual(self.notes, [])
        self.put(entry(queued=ago(hours=49)))
        self.run_job()
        self.run_job()
        self.assertEqual(len(self.notes), 1)
        self.assertIn(RG, self.queued())
        self.assertNotIn("held", self.queued()[RG])
        self.assertEqual(self.posted(), [])

    def test_note_retried_if_discord_was_down(self):
        self.lidarr.found = False
        self.discord_down = True
        self.put(entry(queued=ago(hours=49)))
        self.run_job()
        self.discord_down = False
        self.run_job()
        self.assertEqual(len(self.notes), 1)


class HoldTest(JobCase):
    def assertHeld(self, said, posts=("album",)):
        if not self.queue.exists():
            self.put()
        self.run_job()
        self.assertEqual(self.posted(), list(posts))
        self.assertIn(said, self.queued()[RG]["held"])
        self.assertEqual(len(self.notes), 1)
        self.assertIn(said, self.notes[0])
        self.run_job()  # held: not retried, not said again
        self.assertEqual(self.posted(), list(posts))
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.scans, [])

    def change_item(self, index, **changes):
        def tweak(items):
            items[index].update(changes)
            return items
        self.lidarr.tweak = tweak

    def test_other_album_with_the_same_name(self):
        self.change_item(1, album={"id": 8, "title": "Parang Lime"})
        self.assertHeld("another album")
        self.assertIn("I added the album", self.notes[0])

    def test_rejection(self):
        self.change_item(0, rejections=[{"reason": "Match is not close enough"}])
        self.assertHeld("Match is not close enough")

    def test_unmatched_file(self):
        self.change_item(2, tracks=[])
        self.assertHeld("not matched to exactly one track")

    def test_two_tracks_for_one_file(self):
        self.change_item(2, tracks=self.lidarr.tracks[:2])
        self.assertHeld("not matched to exactly one track")

    def test_two_files_on_one_track(self):
        self.change_item(2, tracks=[dict(self.lidarr.tracks[0])])
        self.assertHeld("same track")

    def test_file_missing_from_preview(self):
        self.lidarr.tweak = lambda items: items[:2]
        self.assertHeld("preview")

    def test_album_has_more_tracks_than_the_folder(self):
        self.release["media"][0]["tracks"].append(
            {"position": 4, "number": "4", "title": "x", "length": 1000})
        self.assertHeld("3 files but the release has 4 tracks", posts=())

    def test_mixed_releases(self):
        self.change_item(2, albumReleaseId=71)
        self.assertHeld("more than one release")

    def test_duration_off(self):
        self.durations["02.m4a"] = "203.5"
        self.assertHeld("3.5s", posts=())

    def test_duration_within_three_seconds_imports(self):
        self.durations["02.m4a"] = "203.0"
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])

    def test_unreadable_duration(self):
        self.durations["02.m4a"] = "N/A"
        self.assertHeld("duration", posts=())

    def test_track_without_a_length(self):
        self.release["media"][0]["tracks"][1]["length"] = None
        self.assertHeld("duration", posts=())

    def test_artist_not_in_lidarr(self):
        self.lidarr.artists = []
        self.assertHeld("artist is not in Lidarr", posts=())

    def test_audio_in_a_subfolder(self):
        (self.folder / "CD2").mkdir()
        (self.folder / "CD2" / "01.flac").touch()
        self.assertHeld("subfolder", posts=())

    def test_no_audio(self):
        for name in self.NAMES:
            (self.folder / name).unlink()
        self.assertHeld("no audio files", posts=())

    def test_folder_gone(self):
        self.put(entry(folder="Various Artists/Nope"))
        self.assertHeld("folder", posts=())

    def test_folder_outside_the_library(self):
        for bad in ("../x", "/etc", "", "Various Artists/../.."):
            with self.subTest(bad=bad):
                self.notes.clear()
                self.put(entry(folder=bad))
                self.run_job()
                self.assertEqual(self.posted(), [])
                self.assertIn("held", self.queued()[RG])

    def test_file_linked_to_another_album(self):
        self.lidarr.trackfiles.append(
            {"path": f"/data/music/{FOLDER}/02.m4a", "albumId": 3,
             "artistId": 5})
        self.assertHeld("already linked", posts=())

    def test_file_linked_under_the_folders_own_artist(self):
        self.lidarr.artists = [
            {"id": 5, "foreignArtistId": ARTIST_MBID, "path": "/data/music/VA"},
            {"id": 6, "foreignArtistId": "other",
             "path": "/data/music/Various Artists"}]
        self.lidarr.trackfiles.append(
            {"path": f"/data/music/{FOLDER}/02.m4a", "albumId": 3,
             "artistId": 6})
        self.assertHeld("already linked", posts=())

    def test_album_partly_imported(self):
        self.lidarr.add_album()
        self.lidarr.link(0, "elsewhere.m4a")
        self.assertHeld("already has 1 of 3", posts=())

    def test_command_failed(self):
        self.lidarr.command_status = "failed"
        self.lidarr.command_links = False
        self.assertHeld("failed", posts=("album", "command"))

    def test_command_completed_but_nothing_linked(self):
        self.lidarr.command_links = False
        self.assertHeld("0 of 3", posts=("album", "command"))

    def test_failed_note_is_sent_later_without_retrying(self):
        self.durations["02.m4a"] = "250"
        self.discord_down = True
        self.put()
        self.run_job()
        self.discord_down = False
        self.run_job()
        self.run_job()
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.posted(), [])

    def test_retry(self):
        self.durations["02.m4a"] = "250"
        self.put()
        self.run_job()
        self.durations.clear()
        self.assertEqual(self.run_job("--retry", RG), 0)
        self.assertNotIn("held", self.queued()[RG])
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])
        self.assertEqual(self.queued(), {})

    def test_retry_of_an_unknown_id(self):
        self.put()
        self.assertEqual(self.run_job("--retry", RG2), 1)


class GateTest(JobCase):
    """Before the album is added: Lidarr's rescan would link and retag."""

    assertHeld = HoldTest.assertHeld

    def test_wrong_title(self):
        self.titles["02.m4a"] = "Something Else"
        self.assertHeld("title", posts=())
        self.assertIn("not in Lidarr", self.notes[0])

    def test_title_of_another_track(self):
        self.titles.update({"01.m4a": "Song 2", "02.m4a": "Song 1"})
        self.assertHeld("title", posts=())

    def test_small_spelling_difference_is_accepted(self):
        self.release["media"][0]["tracks"][0]["title"] = "Anisiedad (live)"
        self.titles["01.m4a"] = "Ansiedad"
        self.put()
        self.run_job()
        self.assertIn("album", self.posted())

    def test_repeated_track_number(self):
        self.release["media"][0]["tracks"][2]["title"] = "Other"
        (self.folder / "03.m4a").rename(self.folder / "02b.m4a")
        self.lidarr.names[2] = "02b.m4a"
        self.assertHeld("02b.m4a", posts=())

    def test_second_disc(self):
        self.release["media"] *= 2
        self.assertHeld("disc", posts=())

    def test_waits_until_lidarr_has_the_verified_release(self):
        ours = self.lidarr.releases[0]["foreignReleaseId"]
        self.lidarr.releases[0]["foreignReleaseId"] = RG2
        self.put()
        self.run_job()
        self.assertEqual((self.posted(), self.notes), ([], []))
        self.assertNotIn("held", self.queued()[RG])
        self.put(entry(queued=ago(hours=49)))
        self.run_job()
        self.run_job()
        self.assertEqual(len(self.notes), 1)
        self.assertIn("the release you verified", self.notes[0])
        self.lidarr.releases[0]["foreignReleaseId"] = ours
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])

    def test_another_edition_would_be_the_default(self):
        ours = {**self.lidarr.releases[0], "monitored": False}
        other = {**ours, "id": 71, "foreignReleaseId": RG2,
                 "monitored": True, "trackCount": 5}
        self.lidarr.releases = [ours, other]
        self.assertHeld("another edition by default; add it by hand",
                        posts=())

    def test_added_only_when_the_verified_release_is_the_default(self):
        other = {**self.lidarr.releases[0], "id": 71, "foreignReleaseId": RG2,
                 "monitored": False, "trackCount": 2}
        self.lidarr.releases.append(other)
        self.put()
        self.run_job()
        body = self.lidarr.posts[0][1]
        self.assertIs(body["anyReleaseOk"], False)
        self.assertEqual(body["releases"], self.lidarr.releases)
        self.assertEqual(self.queued(), {})

    def test_preview_of_another_release(self):
        self.lidarr.add_album(
            [{**self.lidarr.releases[0], "foreignReleaseId": RG2}])
        self.assertHeld("the release you verified", posts=())

    def test_preview_disagrees_about_the_order(self):
        def swap(items):
            items[0]["tracks"], items[1]["tracks"] = (items[1]["tracks"],
                                                      items[0]["tracks"])
            return items
        self.lidarr.tweak = swap
        self.assertHeld("track 2")

    def test_musicbrainz_busy_waits(self):
        self.release = None
        self.put()
        self.run_job()
        self.assertEqual((self.posted(), self.notes), ([], []))
        self.assertNotIn("held", self.queued()[RG])


class RescanTest(JobCase):
    """Adding an album makes Lidarr scan the artist folder and link files."""

    def test_all_linked_by_the_scan_is_success(self):
        self.lidarr.rescan = 3
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album"])
        self.assertEqual(self.queued(), {})
        self.assertIn("imported 3 tracks", self.notes[0])
        self.assertEqual(self.scans, [FOLDER])

    def test_partly_linked_imports_the_rest(self):
        self.lidarr.rescan = 2
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])
        sent, = self.lidarr.posts[1][1]["files"]
        self.assertEqual((sent["path"].rsplit("/", 1)[1], sent["trackIds"]),
                         ("03.m4a", [102]))
        self.assertEqual(self.queued(), {})
        self.assertIn("imported 3 tracks", self.notes[0])

    def test_partly_linked_and_not_clean_is_held_with_the_truth(self):
        self.lidarr.rescan = 2

        def reject(items):
            items[2]["rejections"] = [{"reason": "Not close enough"}]
            return items
        self.lidarr.tweak = reject
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album"])
        self.assertIn("Not close enough", self.queued()[RG]["held"])
        self.assertIn("has 2 of 3 track files", self.notes[0])
        self.assertNotIn("Nothing was imported", self.notes[0])

    def test_scan_still_running_then_checked_next_run(self):
        self.lidarr.rescan, self.lidarr.rescan_polls = 3, job.POLLS + 1
        self.put()
        self.run_job()
        self.assertEqual((self.notes, self.posted()), ([], ["album"]))
        self.run_job()  # still scanning as this run looks
        self.assertEqual((self.notes, self.posted()), ([], ["album"]))
        self.run_job()
        self.assertEqual(self.posted(), ["album"])
        self.assertEqual(self.queued(), {})
        self.assertIn("imported 3 tracks", self.notes[0])

    def test_linked_to_the_wrong_tracks_is_held(self):
        self.lidarr.add_album()
        for i, track in ((0, 1), (1, 0), (2, 2)):
            self.lidarr.link(i, self.NAMES[i], track)
        self.put(entry(added=True, plan={n: i + 1
                                         for i, n in enumerate(self.NAMES)}))
        self.run_job()
        self.assertIn("track 2", self.queued()[RG]["held"])
        self.assertIn("has 3 of 3 track files", self.notes[0])
        self.assertEqual(self.scans, [])

    def test_another_copy_linked_instead_of_ours_is_held(self):
        self.lidarr.add_album()
        for i in range(3):
            self.lidarr.link(i, f"../Other copy/{i}.m4a")
        self.put(entry(added=True))
        self.run_job()
        self.assertIn("not linked", self.queued()[RG]["held"])

    def test_files_are_read_after_the_command_status(self):
        self.lidarr.add_album()
        self.put(entry(importing=True, added=True, command=900))
        real = self.lidarr.handle

        def handle(method, path, query, body):
            if path == "command/900":  # completes just as we ask
                self.lidarr.link_all()
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.run_job()
        self.assertEqual(self.queued(), {})
        self.assertIn("imported 3 tracks", self.notes[0])


class ReviewTest(JobCase):
    def test_scan_links_our_files_to_another_album(self):
        real = self.lidarr.handle

        def handle(method, path, query, body):
            result = real(method, path, query, body)
            if method == "POST" and path == "album":
                self.lidarr.trackfiles.append(
                    {"id": 1, "path": f"/data/music/{FOLDER}/01.m4a",
                     "albumId": 3, "artistId": 5})
            return result
        self.lidarr.handle = handle
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album"])
        self.assertIn("already linked", self.queued()[RG]["held"])
        self.assertIn("has 0 of 3 track files", self.notes[0])

    def test_added_album_that_never_shows_up_is_added_once(self):
        real = self.lidarr.handle

        def handle(method, path, query, body):
            if method == "GET" and path == "album":
                return []
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.put()
        self.run_job()
        self.assertEqual(self.posted(), ["album"])
        self.assertNotIn("held", self.queued()[RG])

    def test_holding_asks_only_about_this_artist(self):
        self.lidarr.artists += [
            {"id": n, "foreignArtistId": str(n), "path": f"/data/music/{n}"}
            for n in range(100, 150)]
        self.lidarr.add_album()
        self.lidarr.link(0, "elsewhere.m4a")
        asked, real = [], self.lidarr.handle

        def handle(method, path, query, body):
            if path == "album":
                asked.append(query["artistId"])
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.put()
        self.run_job()
        self.assertEqual(set(asked), {"5"})

    def test_discord_outage_does_not_block_a_waiting_entry(self):
        self.discord_down = True
        self.put(entry(queued=ago(hours=49), waiting_noted=True,
                       unsent="still waiting"))
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])


class LaterFixesTest(JobCase):
    def test_state_is_saved_before_a_note_is_posted(self):
        seen = []
        real = job.discord
        with mock.patch.object(job, "discord", lambda message: (
                seen.append(self.queued()[RG]), real(message))):
            self.put()
            self.run_job()
            self.lidarr.found = False
            self.put(entry(queued=ago(hours=49)))
            self.run_job()
        self.assertTrue(seen[0]["done"])
        self.assertTrue(seen[1]["waiting_noted"])

    def test_queue_says_an_entry_is_held(self):
        mb_seed.queue_add(entry(held="bad length"))
        with mock.patch.object(mb_seed, "mb_release",
                               lambda mbid: ("yes", RG)):
            mb_seed.enqueue({"title": "Parang Lime", "folder": FOLDER},
                            RELEASE)
        self.assertIn("held: bad length", self.output.getvalue())
        self.assertIn("--retry", self.output.getvalue())
        self.assertNotIn("queued for", self.output.getvalue())

    def test_requeue_keeps_an_import_in_flight(self):
        mb_seed.queue_add(entry(importing=True, added=True, command=900))
        mb_seed.queue_add(entry(folder="Various Artists/Other"))
        saved = self.queued()[RG]
        self.assertEqual((saved["importing"], saved["command"], saved["added"]),
                         (True, 900, True))

    def test_plex_scan_cannot_hang(self):
        calls = []

        def hang(cmd, **kwargs):
            calls.append((cmd, kwargs))
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        with mock.patch("subprocess.run", hang):
            self.assertIn("timed out", ytm_album_import.plex_scan(FOLDER))
        cmd, kwargs = calls[0]
        self.assertTrue(kwargs["timeout"])
        self.assertIn("ConnectTimeout=10", cmd)


class TransientTest(JobCase):
    def test_errors_leave_it_queued_without_a_note(self):
        for path, error in (
                ("", urllib.error.URLError("refused")),
                ("album/lookup", TimeoutError()),
                ("manualimport", urllib.error.HTTPError(
                    "u", 500, "boom", {}, None))):
            with self.subTest(path=path):
                self.lidarr.fail = (path, error)
                self.put()
                self.assertEqual(self.run_job(), 0)
                self.assertNotIn("held", self.queued()[RG])
                self.assertEqual(self.notes, [])

    def test_music_share_not_mounted(self):
        self.put()
        with mock.patch.object(mb_seed, "MUSIC_ROOT", str(self.tmp / "gone")):
            self.run_job()
        self.assertNotIn("held", self.queued()[RG])
        self.assertEqual((self.posted(), self.notes), ([], []))

    def test_tracks_not_loaded_yet(self):
        self.lidarr.tracks, saved = [], self.lidarr.tracks
        self.put()
        self.run_job()
        self.assertNotIn("held", self.queued()[RG])
        self.lidarr.tracks = saved
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])
        self.assertEqual(self.queued(), {})


class CrashTest(JobCase):
    def test_died_after_adding(self):
        self.lidarr.add_album()
        self.put(entry(added=True))
        self.run_job()
        self.assertEqual(self.posted(), ["command"])

    def test_command_still_running_then_done(self):
        self.lidarr.command_status = "started"
        self.lidarr.command_links = False
        self.put()
        self.run_job()
        self.assertEqual(self.notes, [])
        self.assertEqual(self.queued()[RG]["command"], 900)
        self.run_job()  # still running: nothing is sent twice
        self.assertEqual(self.posted(), ["album", "command"])
        self.lidarr.link_all()
        self.lidarr.command_status = "completed"
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])
        self.assertEqual(self.queued(), {})
        self.assertIn("imported 3 tracks", self.notes[0])
        self.assertTrue(self.scans)

    def test_lost_command_id_waits_for_a_running_import(self):
        self.lidarr.add_album()
        self.put(entry(importing=True))
        real = self.lidarr.handle

        def handle(method, path, query, body):
            if method == "GET" and path == "command":
                return [{"name": "ManualImport", "status": "queued"}]
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.run_job()
        self.assertEqual(self.posted(), [])

    def test_command_that_failed_since_the_last_run_is_held(self):
        self.lidarr.add_album()
        self.lidarr.command_status = "failed"
        self.put(entry(importing=True, command=900))
        self.run_job()
        self.assertEqual(self.posted(), [])
        self.assertIn("failed", self.queued()[RG]["held"])

    def test_dry_run_reports_nothing_for_an_interrupted_import(self):
        self.lidarr.add_album()
        self.lidarr.link_all()
        self.put(entry(importing=True, command=900))
        before = self.queue.read_bytes()
        self.run_job("--dry-run")
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertEqual((self.notes, self.scans), ([], []))

    def test_success_note_is_not_lost_when_discord_is_down(self):
        self.discord_down = True
        self.put()
        self.run_job()
        self.assertIn(RG, self.queued())
        self.discord_down = False
        self.run_job()
        self.assertEqual(self.posted(), ["album", "command"])
        self.assertEqual(self.queued(), {})
        self.assertEqual(len(self.notes), 1)

    def test_one_broken_entry_does_not_stop_the_others(self):
        self.put(entry(RG2), entry())

        real = self.lidarr.handle

        def handle(method, path, query, body):
            if RG2 in query.get("term", ""):
                return {"not": "a list"}
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.run_job()
        self.assertEqual(list(self.queued()), [RG2])


class SwitchTest(JobCase):
    def test_pause_file(self):
        self.put()
        self.pause.touch()
        self.lidarr.fail = ("", AssertionError("called"))
        self.assertEqual(self.run_job(), 0)
        self.assertIn("paused", self.output.getvalue())

    def test_dry_run_changes_nothing(self):
        for added in (False, True):
            with self.subTest(added=added):
                if added:
                    self.lidarr.add_album()
                self.put(entry(queued=ago(hours=99)))
                before = self.queue.read_bytes()
                files = sorted(self.queue.parent.iterdir())
                self.assertEqual(self.run_job("--dry-run"), 0)
                self.assertEqual(self.queue.read_bytes(), before)
                self.assertEqual(sorted(self.queue.parent.iterdir()), files)
                self.assertEqual(
                    (self.posted(), self.notes, self.scans), ([], [], []))
        self.assertIn("would import 3", self.output.getvalue())

    def test_dry_run_of_a_problem_and_of_retry(self):
        self.durations["02.m4a"] = "250"
        self.lidarr.add_album()
        self.put()
        before = self.queue.read_bytes()
        self.run_job("--dry-run")
        self.assertIn("would hold", self.output.getvalue())
        self.run_job("--dry-run", "--retry", RG)
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertEqual(self.notes, [])

    def test_corrupt_queue_is_left_alone_and_said_once(self):
        self.queue.parent.mkdir()
        for bad in (b"{not json", b"[]", b'{"x": 1}', b"\xff"):
            with self.subTest(bad=bad):
                self.notes.clear()
                self.queue.with_name("queue.json.corrupt-noted").unlink(
                    missing_ok=True)
                self.queue.write_bytes(bad)
                self.assertEqual(self.run_job(), 1)
                self.assertEqual(self.run_job(), 1)
                self.assertEqual(self.queue.read_bytes(), bad)
                self.assertEqual(len(self.notes), 1)


class QueueTest(JobCase):
    def test_concurrent_writers_lose_nothing(self):
        ids = [f"{n:08}-1111-4111-8111-111111111111" for n in range(20)]
        threads = [threading.Thread(target=mb_seed.queue_add,
                                    args=(entry(i),)) for i in ids]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(self.queued()), ids)

    def test_queued_again_while_the_job_ran_is_kept(self):
        self.put()
        newer = entry(folder="Various Artists/Other", queued=ago(seconds=1))
        real = self.lidarr.handle

        def handle(method, path, query, body):
            if method == "POST" and path == "command":
                mb_seed.queue_add(newer)
            return real(method, path, query, body)
        self.lidarr.handle = handle
        self.run_job()
        saved = self.queued()[RG]
        self.assertEqual((saved["folder"], saved["queued"]),
                         (newer["folder"], newer["queued"]))
        self.assertTrue(saved["importing"] and saved["added"])

    def test_queueing_the_same_album_again_keeps_its_state(self):
        mb_seed.queue_add(entry(held="why"))
        mb_seed.queue_add(entry())
        self.assertEqual(self.queued()[RG]["held"], "why")

    def test_corrupt_queue_is_never_overwritten(self):
        self.queue.parent.mkdir()
        self.queue.write_text("{")
        with self.assertRaises(ValueError):
            mb_seed.queue_add(entry())
        self.assertEqual(self.queue.read_text(), "{")


class EnqueueTest(JobCase):
    """mb_seed's side: draft records the folder, verify and queue enqueue."""

    def setUp(self):
        super().setUp()
        self.album = self.tmp / "album.json"
        self.release = ("yes", RG)
        for patch in (
                mock.patch.dict("os.environ",
                                {"MB_PUBLISH_DIR": str(self.tmp / "pub")}),
                mock.patch.object(mb_seed, "verify",
                                  lambda album, mbid: "ok"),
                mock.patch.object(mb_seed, "seed_fields", lambda album: []),
                mock.patch.object(mb_seed, "mb_release",
                                  lambda mbid: self.release)):
            patch.start()
            self.addCleanup(patch.stop)

    def seed(self, *argv, **album):
        data = {"title": "Parang Lime", "folder": FOLDER, **album}
        self.album.write_text(json.dumps(
            {k: v for k, v in data.items() if v is not None}))
        mb_seed.main([argv[0], str(self.album), RELEASE, *argv[1:]])

    def test_verify_ok_queues(self):
        self.seed("verify")
        saved = self.queued()[RG]
        self.assertEqual((saved["release"], saved["folder"], saved["title"]),
                         (RELEASE, FOLDER, "Parang Lime"))
        self.assertTrue(datetime.datetime.fromisoformat(saved["queued"]).tzinfo)

    def test_verify_only_warns_when_it_cannot_queue(self):
        for album, release in (({"folder": None}, ("yes", RG)),
                               ({"folder": "../x"}, ("yes", RG)),
                               ({"folder": "No/Such"}, ("yes", RG)),
                               ({}, ("unknown", None))):
            with self.subTest(album=album, release=release):
                self.release = release
                self.seed("verify", **album)
                self.assertFalse(self.queue.exists())
                self.assertIn("warning", self.output.getvalue())

    def test_verify_stays_ok_with_a_corrupt_queue(self):
        self.queue.parent.mkdir()
        self.queue.write_text("{")
        self.seed("verify")
        self.assertIn("verify: ok", self.output.getvalue())
        self.assertIn("warning", self.output.getvalue())

    def test_queue_command_takes_a_folder(self):
        self.seed("queue", "--folder", str(self.folder), folder=None)
        self.assertEqual(self.queued()[RG]["folder"], FOLDER)

    def test_queue_command_fails_loudly(self):
        with self.assertRaises(SystemExit):
            self.seed("queue", folder=None)

    def test_draft_records_the_folder(self):
        probe = mock.patch.object(mb_seed, "probe",
                                  lambda path: ({"title": "t"}, 1000))
        with probe:
            self.assertEqual(mb_seed.draft(self.folder)["folder"], FOLDER)
            outside = self.tmp / "elsewhere"
            outside.mkdir()
            (outside / "01.m4a").touch()
            self.assertNotIn("folder", mb_seed.draft(outside))

    def test_folder_is_an_accepted_key(self):
        mb_seed.check_keys({"folder": FOLDER})


if __name__ == "__main__":
    unittest.main()
