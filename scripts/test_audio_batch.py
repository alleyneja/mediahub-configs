import importlib.util, json, os, tempfile, time, unittest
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


class Language(unittest.TestCase):
    """The default stays when it is English or the title's own language; a release flagging a dub does not decide."""
    def test_a_dub_flagged_default_gives_way_to_the_original_language(self):
        self.assertEqual(ab.source_track([a("eac3", 6, "ger", 1), a("eac3", 6, "eng")], "English"), 1)
        self.assertEqual(ab.source_track([a("eac3", 6, "fre", 1), a("eac3", 6, "eng"), a("eac3", 6, "jpn")], "Japanese"), 2)

    def test_english_or_original_default_is_left_alone(self):
        self.assertEqual(ab.source_track([a("eac3", 6, "jpn"), a("eac3", 6, "eng", 1)], "Japanese"), 1)   # an English dub stays
        self.assertEqual(ab.source_track([a("eac3", 6, "eng"), a("eac3", 6, "jpn", 1)], "Japanese"), 1)
        self.assertEqual(ab.source_track([a("eac3", 6, "eng"), a("eac3", 6, "und", 1)], "English"), 1)

    def test_english_when_the_original_is_not_in_the_file(self):
        self.assertEqual(ab.source_track([a("ac3", 2, "cze", 1), a("ac3", 2, "eng")], "Korean"), 1)
        self.assertEqual(ab.source_track([a("ac3", 2, "cze", 1), a("ac3", 2, "pol")], "English"), 0)
        self.assertEqual(ab.source_track([a("ac3", 2, "ger", 1), a("ac3", 2, "eng")], None), 0)          # language unknown

    def test_commentary_is_never_picked(self):
        talk = {**a("ac3", 2, "eng"), "tags": {"language": "eng", "title": "Director's Commentary"}}
        self.assertEqual(ab.source_track([a("eac3", 6, "ger", 1), talk, a("eac3", 6, "eng")], "English"), 2)

    def test_stereo_aac_made_from_a_dub_is_redone(self):
        done = [a("aac", 2, "ger", 1), a("eac3", 6, "ger"), a("eac3", 6, "eng")]
        self.assertIsNone(ab.skip_reason(done, "English"))
        self.assertEqual(ab.source_track(done, "English"), 2)
        self.assertIn("already", ab.skip_reason([a("aac", 2, "jpn", 1), a("eac3", 6, "jpn"), a("eac3", 6, "eng")], "Japanese"))
        self.assertIn("already", ab.skip_reason([a("aac", 2, "eng", 1), a("aac", 2, "ger"), a("eac3", 6, "eng")], "English"))

    def test_convert_one_asks_the_arr_for_the_original_language(self):
        streams = [a("eac3", 6, "ger", 1), a("eac3", 6, "eng")]
        probe = mock.Mock(returncode=0, stdout=json.dumps({"streams": streams}))
        with tempfile.NamedTemporaryFile(suffix=".mkv") as f, mock.patch.object(ab.subprocess, "run", return_value=probe), \
                mock.patch.object(ab, "arr", return_value={"originalLanguage": {"name": "English"}}) as arr, \
                mock.patch.object(ab, "convert_file", return_value=False) as convert:
            ab.convert_one({"app": "radarr", "id": 3, "path": f.name})
        arr.assert_called_with("radarr", "movie/3")
        convert.assert_called_with(f.name, 1)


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


class LongRun(unittest.TestCase):
    """A backlog run lasts weeks."""
    def run_job(self, d, arr, convert, refresh=0, posted=None):
        with mock.patch.object(ab, "STATE", d), mock.patch.object(ab, "DONE", f"{d}/done"), mock.patch.object(ab, "PAUSE", f"{d}/PAUSE"), \
                mock.patch.object(ab, "REFRESH", refresh), mock.patch.object(ab.os.path, "ismount", return_value=True), \
                mock.patch.object(ab.shutil, "disk_usage", return_value=mock.Mock(free=10**13)), mock.patch.object(ab, "arr", side_effect=arr), \
                mock.patch.object(ab, "playing", return_value=set()), mock.patch.object(ab, "convert_one", side_effect=convert), \
                mock.patch.object(ab, "post", side_effect=(posted.append if posted is not None else None)):
            ab.run_new()

    def backlog(self, d, *names):
        for n in names:
            open(f"{d}/{n}", "w").close()
        with open(f"{d}/new.json", "w") as fh:
            json.dump({"since": "2026-01-01T00:00:00Z", "pending":
                       {f"{d}/{n}": {"app": "radarr", "id": 1, "tries": 0, "backlog": True} for n in names}}, fh)

    def test_a_download_arriving_mid_run_is_converted_next(self):
        with tempfile.TemporaryDirectory() as d:
            self.backlog(d, "old1.mkv", "old2.mkv", "old3.mkv")
            imports, order = [], []

            def convert(item):
                order.append(os.path.basename(item["path"]))
                if len(order) == 1:
                    open(f"{d}/fresh.mkv", "w").close()
                    imports.append(rec(f"{d}/fresh.mkv"))
                return "OK"
            # like the real history call, each import is returned once
            self.run_job(d, lambda app, path: [imports.pop() for _ in list(imports)] if app == "sonarr" else [], convert)
            self.assertEqual(order[:3], ["old1.mkv", "fresh.mkv", "old2.mkv"])

    def test_failures_are_reported_while_the_run_is_still_going(self):
        with tempfile.TemporaryDirectory() as d:
            self.backlog(d, "bad.mkv", "a.mkv", "b.mkv", "c.mkv")
            posted, seen = [], []

            def convert(item):
                seen.append(len(posted))
                return "FAIL x" if item["path"].endswith("bad.mkv") else "OK"
            self.run_job(d, lambda app, path: [], convert, posted=posted)
            self.assertEqual(len(posted), 1)
            self.assertEqual(seen[-1], 1)          # posted before the last file, not at the end

    def test_arr_down_mid_run_does_not_stop_the_work(self):
        with tempfile.TemporaryDirectory() as d:
            self.backlog(d, "a.mkv", "b.mkv")
            calls, done = [], []

            def arr(app, path):
                calls.append(app)
                if len(calls) > 2:
                    raise OSError("sonarr restarting")
                return []
            self.run_job(d, arr, lambda item: done.append(1) or "OK")
            self.assertEqual(len(done), 2)

    def test_a_hung_conversion_is_killed_with_its_children(self):
        with tempfile.TemporaryDirectory() as d:
            fake = f"{d}/add-stereo-audio.sh"
            with open(fake, "w") as fh:
                fh.write(f'#!/bin/sh\ntouch "$1.new"\n(sleep 2; touch {d}/survived) &\nsleep 30\n')
            os.chmod(fake, 0o755)
            open(f"{d}/a.mkv", "w").close()
            with mock.patch.object(ab, "HERE", d), mock.patch.object(ab, "TIMEOUT", 0.5):
                self.assertFalse(ab.convert_file(f"{d}/a.mkv", 0))
            time.sleep(2.5)
            self.assertFalse(os.path.exists(f"{d}/survived"))
            self.assertFalse(os.path.exists(f"{d}/a.mkv.new"))


class Library(unittest.TestCase):
    def test_add_library_queues_movies_then_episodes_behind_everything(self):
        def arr(app, path):
            if path == "movie":
                return [{"id": 3, "movieFile": {"path": "/data/movies/M/m.mkv"}}, {"id": 4}]
            if path == "series":
                return [{"id": 7}]
            return [{"path": "/data/tv/S/e1.mkv"}, {"path": "/data/tv/S/e2.mkv"}]
        pending = {"/mnt/media/tv/S/e2.mkv": {"app": "sonarr", "id": 7, "tries": 1}}
        with mock.patch.object(ab, "arr", side_effect=arr):
            ab.add_library(pending)
        self.assertEqual(list(pending), ["/mnt/media/tv/S/e2.mkv", "/mnt/media/movies/M/m.mkv", "/mnt/media/tv/S/e1.mkv"])
        self.assertTrue(all(v["backlog"] for v in pending.values()))
        self.assertEqual(pending["/mnt/media/tv/S/e2.mkv"]["tries"], 1)


if __name__ == "__main__":
    unittest.main()
