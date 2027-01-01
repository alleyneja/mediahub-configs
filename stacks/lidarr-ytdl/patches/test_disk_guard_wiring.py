"""processing.process_album_download with the disk guard in place. The real processing.py runs;
the app modules that exist only in the image are stubbed. Run on its own:
python3 -m unittest test_disk_guard_wiring"""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DOWNLOAD_PATH"] = tempfile.mkdtemp()


class Stub(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = mock.MagicMock(name=f"{self.__name__}.{name}")
        setattr(self, name, value)
        return value


for name in ("logutil", "models", "config", "downloader", "fingerprint", "lidarr", "metadata",
             "notifications", "utils"):
    sys.modules[name] = Stub(name)
sys.modules["utils"].BaseNotMountedError = type("BaseNotMountedError", (Exception,), {})
sys.modules["utils"].sanitize_filename = lambda s: s.replace("/", "")

import disk_guard
import processing


def track(id, title, has=False):
    return {"id": id, "title": title, "duration": 200000, "hasFile": has,
            "trackNumber": str(id), "absoluteTrackNumber": id, "mediumNumber": 1}


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, "Artist", "Album (2001)")
        os.makedirs(self.folder)
        self.tracks = [track(1, "Linked"), track(2, "Unsure"), track(3, "Absent")]
        self.posts, self.fail, self.downloaded = [], None, None
        self.length = {"01 - Linked.mp3": 200, "02 - Unsure.mp3": 260}
        for name in self.length:
            open(os.path.join(self.folder, name), "w").close()
        cfg = {"lidarr_path": self.tmp.name, "audio_format": "mp3", "skip_owned_titles": False,
               "track_retry_backoff": False, "save_cover_art_file": False}
        self.notices = mock.Mock()

        def read(path):
            return {"title": "", "album": "", "track": 0, "disc": 0, "lossless": False,
                    "bitrate": 320, "length": self.length[os.path.basename(path)]}

        def download(wanted, *a, **k):
            self.downloaded = [t["title"] for t in wanted]
            return [], [], 0, {}
        for target, attr, value in (
                (processing, "lidarr_request", self.api), (processing, "load_config", lambda: dict(cfg)),
                (processing, "lidarr_request_with_retry", mock.Mock()),
                (processing, "get_valid_release_id", lambda a: 71),
                (processing, "send_notifications", self.notices), (processing, "_download_tracks", download),
                (processing, "_handle_post_download", lambda *a, **k: {"success": True}),
                (processing, "_send_album_notification", mock.Mock()),
                (processing, "_hinted_ytmusic_album", lambda *a: {}),
                (processing, "_DISK_GUARD_REPORTED", os.path.join(self.tmp.name, "reported.json")),
                (processing.models, "add_log", mock.Mock()),
                (disk_guard.untracked_files, "__defaults__", (read,)),
                (disk_guard.find, "__defaults__", (read,)), (disk_guard.time, "sleep", lambda s: None)):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def api(self, endpoint, method="GET", data=None, params=None):
        if self.fail and endpoint.startswith(self.fail):
            return {"error": "boom"}
        if method == "POST":
            self.posts.append(data)
            self.tracks[0]["hasFile"] = True
            return {"id": 5}
        if endpoint == "command/5":
            return {"status": "completed"}
        if endpoint == "trackfile?unmapped=true":
            return [{"path": f"/data/music/Artist/Album (2001)/{n}"} for n in self.length]
        if endpoint.startswith("trackfile"):
            return []
        if endpoint.startswith("track?"):
            return [dict(t) for t in self.tracks]
        return {"id": 9, "title": "Album", "releaseDate": "2001", "releases": [{"id": 71, "monitored": True}],
                "artist": {"id": 3, "artistName": "Artist", "path": "/data/music/Artist"}}

    def test_links_holds_and_downloads_the_rest(self):
        # the scheduler, a hand-queued album and a client grab all take this path
        for kw in ({}, {"ignore_backoff": True}, {"client_grab": True}):
            self.tracks[0]["hasFile"], self.downloaded = False, None
            processing.process_album_download(9, **kw)
            self.assertEqual(self.downloaded, ["Absent"], kw)
        self.assertEqual([f["trackIds"] for p in self.posts for f in p["files"]], [[1]] * 3)
        held = [c for c in self.notices.call_args_list if "Maybe already on disk" in c.args[0]]
        self.assertEqual(len(held), 1)  # reported once
        self.assertIn("Unsure", held[0].kwargs["embed_data"]["description"])
        self.assertEqual(sorted(os.listdir(self.folder)), sorted(self.length))  # nothing removed

    def test_nothing_left_to_download(self):
        self.tracks.pop()
        res = processing.process_album_download(9)
        self.assertTrue(res["success"])
        self.assertIsNone(self.downloaded)
        self.assertTrue(processing.models.add_log.called)  # starts the scheduler's retry cooldown

    def test_error_downloads_nothing(self):
        for self.fail in ("trackfile", "command"):
            self.tracks[0]["hasFile"] = False
            self.assertIn("error", processing.process_album_download(9))
            self.assertIsNone(self.downloaded)
        self.assertEqual(processing.models.add_log.call_args.kwargs["log_type"], "album_error")

    def test_off_switch_and_force(self):
        with mock.patch.dict(os.environ, DISK_GUARD="false"):
            processing.process_album_download(9)
        self.assertEqual(len(self.downloaded), 3)
        processing.process_album_download(9, force=True)
        self.assertEqual(len(self.downloaded), 3)
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
