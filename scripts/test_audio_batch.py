import importlib.util, json, os, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ab", os.path.join(HERE, "audio-batch.py"))
ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)


def a(codec, ch, lang="eng", default=0):
    return {"codec_name": codec, "channels": ch, "tags": {"language": lang}, "disposition": {"default": default}}


class SkipReason(unittest.TestCase):
    def test_surround_english_is_converted(self):
        self.assertIsNone(ab.skip_reason([a("eac3", 6, default=1)]))
        self.assertIsNone(ab.skip_reason([a("ac3", 6, "und"), a("aac", 2)]))

    def test_already_stereo_aac(self):
        self.assertIn("already", ab.skip_reason([a("aac", 2)]))

    def test_foreign_first_and_non_first_default_are_converted(self):
        # both languages stay and the stereo track is built from the default one, so nothing skips for these reasons now
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "ger", 1), a("eac3", 6, "eng")]))
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "eng"), a("aac", 2, "jpn", 1)]))

    def test_source_track_is_the_default_one(self):
        self.assertEqual(ab.source_track([a("eac3", 6, "eng"), a("aac", 2, "jpn", 1)]), 1)
        self.assertEqual(ab.source_track([a("eac3", 6, "jpn"), a("eac3", 6, "eng")]), 0)
        self.assertEqual(ab.source_track([a("eac3", 6, "jpn", 1), a("eac3", 6, "eng", 1)]), 0)

    def test_foreign_only_is_converted(self):
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "spa", 1)]))

    def test_no_audio(self):
        self.assertIn("no audio", ab.skip_reason([]))


def rec(path, series=7):
    return {"seriesId": series, "data": {"importedPath": path}}


class NewImports(unittest.TestCase):
    def test_add_imports_maps_paths_and_dedupes(self):
        pending = ab.add_imports({}, "sonarr", [rec("/data/tv/S/e01e02.mkv"), rec("/data/tv/S/e01e02.mkv")])
        self.assertEqual(pending, {"/mnt/media/tv/S/e01e02.mkv": {"app": "sonarr", "id": 7, "tries": 0}})
        movie = ab.add_imports({}, "radarr", [{"movieId": 3, "data": {"importedPath": "/data/movies/M/m.mp4"}}])
        self.assertEqual(movie["/mnt/media/movies/M/m.mp4"]["id"], 3)

    def test_upgrade_resets_tries(self):
        pending = {"/mnt/media/tv/a.mkv": {"app": "sonarr", "id": 7, "tries": 1}}
        self.assertEqual(ab.add_imports(pending, "sonarr", [rec("/data/tv/a.mkv")])["/mnt/media/tv/a.mkv"]["tries"], 0)

    def test_settle(self):
        p = {k: {"tries": 0} for k in ("ok", "skip", "bad")}
        self.assertFalse(ab.settle(p, "ok", "OK"))
        self.assertFalse(ab.settle(p, "skip", "SKIP already stereo AAC first"))
        self.assertFalse(ab.settle(p, "bad", "FAIL x"))
        self.assertEqual(list(p), ["bad"])
        self.assertTrue(ab.settle(p, "bad", "FAIL x"))
        self.assertEqual(p, {})

    def test_arr_down_keeps_the_cursor(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ab, "STATE", d), mock.patch.object(ab, "PAUSE", f"{d}/PAUSE"), \
                mock.patch.object(ab.os.path, "ismount", return_value=True), \
                mock.patch.object(ab.shutil, "disk_usage", return_value=mock.Mock(free=10**13)), \
                mock.patch.object(ab, "arr", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                ab.run_new()
            self.assertFalse(os.path.exists(f"{d}/new.json"))

    def test_plex_unreachable_leaves_files_pending(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ab, "STATE", d), mock.patch.object(ab, "DONE", f"{d}/done"), \
                mock.patch.object(ab, "PAUSE", f"{d}/PAUSE"), mock.patch.object(ab.os.path, "ismount", return_value=True), \
                mock.patch.object(ab.shutil, "disk_usage", return_value=mock.Mock(free=10**13)), \
                mock.patch.object(ab, "arr", side_effect=lambda app, path: [rec(f"{d}/a.mkv")] if app == "sonarr" else []), \
                mock.patch.object(ab, "playing", side_effect=OSError("r9 off")):
            open(f"{d}/a.mkv", "w").close()
            self.assertEqual(ab.run_new(), [])
            with open(f"{d}/new.json") as fh:
                self.assertEqual(len(json.load(fh)["pending"]), 1)

    def test_failure_message(self):
        paths = [f"/mnt/media/tv/Show/Episode number {i:03d} with a fairly long title.mkv" for i in range(100)]
        msg = ab.failure_message(paths)
        self.assertLess(len(msg), 1900)
        self.assertIn("100 file", msg)
        self.assertIn("Episode number 000", msg)
        self.assertNotIn("/mnt/media", msg)

    def test_nas_dropping_mid_run_keeps_pending(self):
        # mounted at the start, gone afterwards: missing files must not be read as deleted
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ab, "STATE", d), mock.patch.object(ab, "PAUSE", f"{d}/PAUSE"), \
                mock.patch.object(ab.os.path, "ismount", side_effect=[True, False, False]), \
                mock.patch.object(ab.shutil, "disk_usage", return_value=mock.Mock(free=10**13)), \
                mock.patch.object(ab, "arr", side_effect=lambda app, path: [rec(f"{d}/gone.mkv")] if app == "sonarr" else []):
            with self.assertRaises(SystemExit):
                ab.run_new()
            with open(f"{d}/new.json") as fh:
                self.assertEqual(len(json.load(fh)["pending"]), 1)


if __name__ == "__main__":
    unittest.main()
