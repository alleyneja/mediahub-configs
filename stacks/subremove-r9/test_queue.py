from unittest import mock
import subprocess
import io
import os, tempfile, time, unittest
import subqueue

SHOWS = [{"name": "A", "series": 1, "area": [1, 2, 3, 4]}, {"name": "B", "series": 2, "area": None}]

class Candidates(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def touch(self, rel, age=3600):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
        os.utime(p, (time.time() - age,) * 2)

    def keys(self, state=None):
        return [c[0] for c in subqueue.candidates(SHOWS, [self.root], state or {"done": [], "failed": {}})]

    def test_finds_finished_episodes_in_order(self):
        self.touch("x/A - S01E002.avi"); self.touch("y/z/A - S01E001.avi")
        self.assertEqual(self.keys(), ["A - S01E001", "A - S01E002"])

    def test_skips_partial_and_fresh_files(self):
        self.touch("A - S01E001.avi.!qB"); self.touch("A - S01E002.avi", age=5)
        self.assertEqual(self.keys(), [])

    def test_skips_done_and_twice_failed_but_retries_once(self):
        for n in (1, 2, 3):
            self.touch(f"A - S01E00{n}.avi")
        state = {"done": ["A - S01E001"], "failed": {"A - S01E002": 2, "A - S01E003": 1}}
        self.assertEqual(self.keys(state), ["A - S01E003"])

    def test_holds_show_without_measured_area(self):
        self.touch("B - S01E001.avi")
        self.assertEqual(self.keys(), [])

class PauseMarker(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "pause")

    def test_no_marker_means_not_paused(self):
        self.assertFalse(subqueue.marker_active(self.path))

    def test_fresh_marker_pauses(self):
        open(self.path, "w").close()
        self.assertTrue(subqueue.marker_active(self.path))

    def test_stale_marker_is_ignored(self):
        open(self.path, "w").close()
        old = time.time() - subqueue.MARKER_MAX_AGE - 60
        os.utime(self.path, (old, old))
        self.assertFalse(subqueue.marker_active(self.path))

class PlexPlaybackTest(unittest.TestCase):
    def test_plex_playback_does_not_pause_the_queue(self):
        # playback uses the card's separate decode/encode units (2026-12-12); only gaming and hand runs pause us
        video = io.BytesIO(b'<MediaContainer><Video title="b"></Video></MediaContainer>')
        idle = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        with mock.patch.object(subqueue, "sh", return_value=idle), \
             mock.patch.object(subqueue, "marker_active", return_value=False), \
             mock.patch("urllib.request.urlopen", return_value=video), \
             mock.patch("os.path.exists", return_value=False):
            self.assertFalse(subqueue.busy())


if __name__ == "__main__":
    unittest.main()
