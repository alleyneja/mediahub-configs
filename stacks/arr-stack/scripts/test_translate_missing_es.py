import importlib.util, json, os, subprocess, tempfile, unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ["BAZARR_APIKEY"] = "unit-test-key"
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tme", os.path.join(HERE, "bazarr-translate-missing-es.py"))
tme = importlib.util.module_from_spec(spec); spec.loader.exec_module(tme)

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        p = lambda n: os.path.join(self.d.name, n)
        self.patches = [mock.patch.object(tme, n, v) for n, v in [
            ("BLOCKLIST_PATH", p("block.json")), ("STATE_PATH", p("state.json")),
            ("COOLDOWN_PATH", p("cool.json")), ("LOG_PATH", p("log")),
            ("log", lambda m: self.logs.append(m))]]
        for x in self.patches: x.start()
        self.logs = []

    def tearDown(self):
        for x in self.patches: x.stop()
        self.d.cleanup()

    def write_block(self, d):
        with open(tme.BLOCKLIST_PATH, "w") as f:
            json.dump(d, f)


class Expiry(Base):
    def test_legacy_entries_are_stamped_not_released(self):
        self.write_block({"episode": {"1": 2, "2": 1}, "movie": {}})
        self.assertEqual(tme.expire_blocklist(NOW), 0)
        self.assertIn("episode:1", tme.load_state()["failed_at"])
        self.assertNotIn("episode:2", tme.load_state()["failed_at"])  # only one failure: not excluded

    def test_released_after_14_days(self):
        self.write_block({"episode": {"1": 2, "2": 2}, "movie": {"9": 3}})
        st = tme.load_state()
        st["failed_at"] = {"episode:1": (NOW - timedelta(days=15)).isoformat(),
                           "episode:2": (NOW - timedelta(days=3)).isoformat(),
                           "movie:9": (NOW - timedelta(days=20)).isoformat()}
        tme.save_state(st)
        self.assertEqual(tme.expire_blocklist(NOW), 2)
        att = tme.load_attempts()
        self.assertEqual(att, {"episode": {"2": 2}, "movie": {}})

    def test_record_failure_stamps_time(self):
        self.write_block({"episode": {}, "movie": {}})
        self.assertEqual(tme.record_failure("episode", 5), 1)
        self.assertIn("episode:5", tme.load_state()["failed_at"])


class RateLimitState(Base):
    def test_recently_rate_limited_window(self):
        tme.note_rate_limit("episode", 7, NOW - timedelta(hours=5))
        self.assertTrue(tme.recently_rate_limited("episode", 7, now=NOW))
        self.assertFalse(tme.recently_rate_limited("episode", 7, now=NOW + timedelta(hours=16)))
        self.assertFalse(tme.recently_rate_limited("episode", 8, now=NOW))

    def test_counts_and_clear(self):
        self.assertEqual(tme.note_rate_limit("episode", 7), 1)
        self.assertEqual(tme.note_rate_limit("episode", 7), 2)
        tme.clear_rate_limit("episode", 7)
        self.assertEqual(tme.note_rate_limit("episode", 7), 1)


class Main(Base):
    def run_main(self, results, items):
        """results: dict item_id -> list of results returned on successive calls."""
        calls = []
        def fake_process(kind, item):
            i = item["sonarrEpisodeId"] if kind == "episode" else item["radarrId"]
            calls.append((kind, i)); return results[i].pop(0)
        self.write_block({"episode": {}, "movie": {}})
        with mock.patch.object(tme, "get_wanted", lambda k, a: [dict(sonarrEpisodeId=i) for i in items] if k == "episode" else []), \
             mock.patch.object(tme, "process_one", fake_process), \
             mock.patch.object(tme.time, "sleep"), \
             mock.patch.object(tme, "write_cooldown_until_next_quota_reset", lambda: NOW):
            tme.main()
        return calls

    def test_poison_item_is_deferred_and_others_proceed(self):
        calls = self.run_main({1: ["rate_limited", "ok"], 2: ["ok"], 3: ["ok"]}, [1, 2, 3])
        self.assertEqual(calls, [("episode", 1), ("episode", 2), ("episode", 3), ("episode", 1)])
        self.assertFalse(os.path.exists(tme.COOLDOWN_PATH))

    def test_item_limited_twice_is_skipped_but_never_blocklisted(self):
        calls = self.run_main({1: ["rate_limited", "rate_limited"], 2: ["ok"]}, [1, 2])
        self.assertEqual(calls, [("episode", 1), ("episode", 2), ("episode", 1)])
        self.assertTrue(tme.recently_rate_limited("episode", 1))
        self.assertEqual(tme.load_attempts()["episode"], {})

    def test_item_limited_on_three_separate_days_counts_as_failure(self):
        for _ in range(2): tme.note_rate_limit("episode", 1)
        self.run_main({1: ["rate_limited", "rate_limited"]}, [1])
        self.assertEqual(tme.load_attempts()["episode"], {"1": 1})

    def test_three_in_a_row_stops_with_cooldown(self):
        calls = self.run_main({i: ["rate_limited"] for i in range(1, 6)}, [1, 2, 3, 4, 5])
        self.assertEqual(len(calls), 3)
        self.assertTrue(any("STOPPING" in m for m in self.logs))
        self.assertTrue(any("run ended early" in m for m in self.logs))

    def test_success_resets_the_streak(self):
        calls = self.run_main({1: ["rate_limited", "ok"], 2: ["ok"], 3: ["rate_limited", "ok"], 4: ["ok"]},
                              [1, 2, 3, 4])
        self.assertFalse(any("STOPPING" in m for m in self.logs))
        self.assertEqual(len(calls), 6)

    def test_success_clears_rate_limit_memory(self):
        tme.note_rate_limit("episode", 1)
        self.run_main({1: ["ok"]}, [1])
        self.assertEqual(tme.load_state()["rl"], {})


class Classify(Base):
    def test_missing_candidates_is_a_file_problem_not_a_rate_limit(self):
        now = datetime.now(tme.BAZARR_LOG_TZ)
        line = (f"{now:%Y-%m-%d %H:%M:%S} | ERROR | BAZARR encountered an error translating with Gemini: 'candidates'\n")
        p = os.path.join(self.d.name, "bazarr.log")
        with open(p, "w") as f:
            f.write(line)
        with mock.patch.object(tme, "BAZARR_LOG_PATH", p):
            cat, _ = tme.classify_bazarr_log_error_since(datetime.now(timezone.utc) - timedelta(seconds=30), "/x")
        self.assertEqual(cat, "malformed_json")


class ApiKeyNeverPrinted(Base):
    def test_patch_timeout_returns_without_the_command(self):
        def boom(*a, **k): raise subprocess.TimeoutExpired(a[0], 30)
        with mock.patch.object(tme.subprocess, "run", boom):
            self.assertEqual(tme.api_patch({"a": "b"}), "timeout")

    def test_get_timeout_message_has_no_key(self):
        def boom(*a, **k): raise subprocess.TimeoutExpired(a[0], 30)
        with mock.patch.object(tme.subprocess, "run", boom):
            with self.assertRaises(RuntimeError) as cm:
                tme.api_get("/episodes")
        self.assertNotIn("unit-test-key", str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)


if __name__ == "__main__":
    unittest.main()
