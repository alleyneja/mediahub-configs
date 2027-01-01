"""Run: python3 scripts/test_lidarr_ytdl_audit.py

Cases are the real tracks from the Oct 17 false-positive deletions (#80), as
(actual_s, musicbrainz_s, youtube_s, acoustid_score) -> expected verdict.
"""
import importlib.util
import os
import unittest

spec = importlib.util.spec_from_file_location(
    "audit", os.path.join(os.path.dirname(__file__), "lidarr-ytdl-audit.py"))
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

CASES = {
    "jodeci freek'n you (truncated vs its source)": ((274, 379, 380, 0.99), "delete"),
    "jodeci get on up (truncated)": ((200, 248, 249, 0.0), "delete"),
    "midland i wish you would (+12%, verified)": ((194, 173, 173, 0.99), "review"),
    "logic my story (matches its source, +14%)": ((190, 166, 190, 0.0), "review"),
    "logic march 2007 (-11%, unverified)": ((138, 156, 0, 0.0), "review"),
    "eslabon besame (-10%)": ((190, 210, 0, 0.0), "review"),
    "ricky martin vuelve (+46% but AcoustID verified)": ((308, 211, 0, 0.99), "review"),
    "eslabon carmen (63s vs 189s, unverified)": ((63, 189, 0, 0.0), "delete"),
    "lofi compilation wrong audio": ((300, 70, 300, 0.0), "delete"),
    "good track": ((312, 311, 312, 0.96), "ok"),
    "good track within tolerance": ((276, 271, 0, 0.0), "ok"),
    "source padded, file matches MusicBrainz": ((379, 379, 395, 0.97), "ok"),
    # MusicBrainz has no length (0) = unknown, never "100% off"
    "sinatra sunflower (MB unknown, matches its source)": ((200, 0, 201, 0.0), "review"),
    "russ paddington (MB unknown, no source length)": ((152, 0, 0, 0.0), "review"),
    "MB unknown, AcoustID verified": ((182, 0, 182, 0.96), "ok"),
    "MB unknown but truncated vs its source": ((150, 0, 250, 0.0), "delete"),
}


class Decide(unittest.TestCase):
    def test_cases(self):
        for name, (args, want) in CASES.items():
            with self.subTest(name):
                self.assertEqual(audit.decide(*args)[0], want)

    def test_last_resort_is_never_deleted(self):
        # a 200s cut of a source listed at 249s would be "truncated"...
        self.assertEqual(audit.decide(200, 248, 249, 0.0)[0], "delete")
        # ...unless the downloader documented it as a deliberate last resort
        self.assertEqual(audit.decide(200, 248, 249, 0.0, last_resort=True)[0], "review")
        # last resort never turns a good or review verdict into something else
        self.assertEqual(audit.decide(312, 311, 312, 0.96, last_resort=True)[0], "ok")
        self.assertEqual(audit.decide(194, 173, 173, 0.99, last_resort=True)[0], "review")

    def test_identity_failure_never_deletes(self):
        self.assertEqual(audit.decide(63, 189, 0, 0.0, identity_ok=False)[0], "unverifiable")

    def test_no_mb_length_is_not_a_crash(self):
        self.assertEqual(audit.decide(100, 0, 0, 0.0)[0], "review")


class TrackNumber(unittest.TestCase):
    def test_per_disc_absolute_numbers_get_unique_positions(self):
        # Ed Sheeran "5": absoluteTrackNumber restarts each disc, two tracks called Homeless
        tr = [{"id": 10 * d + n, "mediumNumber": d, "trackNumber": n, "absoluteTrackNumber": n}
              for d in (1, 2, 3) for n in (1, 2, 3)]
        nums = [audit.track_file_number(x, tr) for x in tr]
        self.assertEqual(sorted(nums), list(range(1, 10)))
        self.assertEqual(audit.track_file_number(tr[4], tr), 5)  # disc 2 track 2

    def test_album_wide_absolute_and_single_disc_unchanged(self):
        tr = [{"id": i, "mediumNumber": 1 + i // 2, "trackNumber": 1 + i % 2, "absoluteTrackNumber": i + 1} for i in range(4)]
        self.assertEqual([audit.track_file_number(x, tr) for x in tr], [1, 2, 3, 4])
        one = [{"id": i, "mediumNumber": 1, "trackNumber": i + 1, "absoluteTrackNumber": i + 1} for i in range(3)]
        self.assertEqual([audit.track_file_number(x, one) for x in one], [1, 2, 3])


class Identity(unittest.TestCase):
    def test_name_and_mtime(self):
        import tempfile, time
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "02 - Freek'n You.mp3")
            open(p, "w").close()
            row = {"track_number": 2, "timestamp": time.time() - 30}
            self.assertTrue(audit.is_downloaders_file(p, row))
            self.assertFalse(audit.is_downloaders_file(p, {**row, "track_number": 3}))
            self.assertFalse(audit.is_downloaders_file(p, {**row, "timestamp": time.time() + 3600}))


    def test_lidarr_renamed_file_still_identified(self):
        import tempfile, time
        row = {"track_number": 2, "timestamp": time.time() - 30}
        with tempfile.TemporaryDirectory() as d:
            for name, want in (("Ed Sheeran - 5 - 02 - So.mp3", True),
                               ("Frank Sinatra - The Complete Hits 1943-62 - 132 - Granada.mp3", False),
                               ("03 - Other.mp3", False)):
                p = os.path.join(d, name)
                open(p, "w").close()
                self.assertEqual(audit.is_downloaders_file(p, row), want, name)

    def test_multidisc_rename_uses_per_disc_number(self):
        import tempfile, time
        row = {"track_number": 28, "timestamp": time.time() - 30}  # downloader's album-wide number
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "Nat King Cole - The Christmas Song - 14 - Silent Night.mp3")
            open(p, "w").close()
            self.assertFalse(audit.is_downloaders_file(p, row))
            self.assertTrue(audit.is_downloaders_file(p, row, 14))
            self.assertFalse(audit.is_downloaders_file(p, row, 13))


class Stranded(unittest.TestCase):
    def test_only_downloader_named_audio_counts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for n in ("01 - Intro.mp3", "02 - Song.flac", "03 - Song.lrc", "cover.jpg",
                      "Artist - Album - 01 - Intro.mp3"):
                open(os.path.join(d, n), "w").close()
            self.assertEqual(audit.stranded_downloads(d), ["01 - Intro.mp3", "02 - Song.flac"])
        self.assertEqual(audit.stranded_downloads("/nonexistent/dir"), [])


class LinkUnlinked(unittest.TestCase):
    def test_spare_copy_never_replaces_a_linked_file(self):
        """After the disk guard links an original, the old YouTube copy is the untracked one."""
        def item(path, tid):
            return {"path": path, "album": {"id": 9}, "tracks": [{"id": tid}], "artist": {"id": 3},
                    "albumReleaseId": 71, "quality": {}}

        def http(method, url, headers=None, body=None):
            if "/manualimport" in url:
                return [item("/m/01 - A.mp3", 1), item("/m/02 - B.mp3", 2)]
            if "/trackfile" in url:
                return [{"path": "/m/A.flac"}]
            if "/track?" in url:
                return [{"id": 1, "hasFile": True}, {"id": 2, "hasFile": False}]
            posts.append(body)
        posts, real, sleep = [], audit.http, audit.time.sleep
        audit.http, audit.time.sleep = http, lambda s: None
        try:
            self.assertEqual(audit.link_unlinked(9, "/m", {}, True), 1)
        finally:
            audit.http, audit.time.sleep = real, sleep
        self.assertEqual([f["trackIds"] for f in posts[0]["files"]], [[2]])


class RenameSweep(unittest.TestCase):
    """rename_downloader_files moves sidecars and covers along, never another album's files."""

    def rename(self, before, moved="A/01 - Song.mp3"):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            for rel in before + ["B/keep.nfo"]:
                os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                open(os.path.join(root, rel), "w").close()
            new = "B/X - B - 01 - Song.mp3"

            def http(method, url, headers=None, body=None):
                if "/rename?" in url:
                    return [{"existingPath": os.path.join(root, moved), "newPath": os.path.join(root, new),
                             "trackFileId": 1}]
                if method == "POST":  # Lidarr moves the audio itself
                    os.rename(os.path.join(root, moved), os.path.join(root, new))
                    return {"id": 5}
                return {"status": "completed"}
            real, audit.http = audit.http, http
            try:
                self.assertEqual(audit.rename_downloader_files(9, 3, {}, True), 1)
            finally:
                audit.http = real
            return {os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs}

    def test_other_albums_files_stay_when_audio_remains(self):
        stay = ["A/X - A - 02 - Tune.flac", "A/X - A - 02 - Tune.lrc", "A/cover.jpg", "A/album.nfo"]
        after = self.rename(["A/01 - Song.mp3", "A/01 - Song.lrc"] + stay)
        self.assertEqual(after, set(stay) | {"B/X - B - 01 - Song.mp3", "B/X - B - 01 - Song.lrc", "B/keep.nfo"})

    def test_audio_in_a_disc_folder_counts(self):
        after = self.rename(["A/01 - Song.mp3", "A/cover.jpg", "A/CD 02/X - A - 01 - Tune.opus"])
        self.assertIn("A/cover.jpg", after)

    def test_sidecar_shared_with_a_remaining_copy_stays(self):
        after = self.rename(["A/01 - Song.mp3", "A/01 - Song.lrc", "A/01 - Song.flac"])
        self.assertIn("A/01 - Song.lrc", after)

    def test_emptied_folder_is_still_swept(self):
        after = self.rename(["A/01 - Song.mp3", "A/cover.jpg"])
        self.assertEqual(after, {"B/X - B - 01 - Song.mp3", "B/cover.jpg", "B/keep.nfo"})


if __name__ == "__main__":
    unittest.main()
