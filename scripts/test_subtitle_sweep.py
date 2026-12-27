import importlib.util, json, os, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, file):
    s = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
    return m


sw = load("sw", "subtitle-sweep-es.py")


class MeasureIsolation(unittest.TestCase):
    def test_two_measurements_never_share_a_file_in_the_container(self):
        used = []

        def fake(cmd, **kw):
            used.append(tuple(a for a in cmd if "/tmp/gate" in a and "measure_container" not in a))
            if cmd[1] == "cp" and cmd[2].startswith("bazarr:"):
                open(cmd[3], "w").close()
        with mock.patch.object(sw.gate.subprocess, "run", side_effect=fake):
            sw.gate.measure([{"sub_c": "/a", "video_c": "/v", "sub": "/a"}])
            first, used[:] = {a for c in used for a in c}, []
            sw.gate.measure([{"sub_c": "/a", "video_c": "/v", "sub": "/a"}])
        self.assertFalse(first & {a for c in used for a in c})


class RateLimit(unittest.TestCase):
    def test_one_rate_limit_does_not_write_the_day_long_cooldown(self):
        ok, off = ["PASS", []], ["FAIL", ["a usable window reads +3.3 s"]]
        r = {"en": ok, "es": off}
        t = mock.MagicMock()
        t.row.return_value = ("movie", 1, 2, "Some Movie")
        t.quota_out.return_value = False
        p = {"video": "/v.mkv", "en": "/a.en.srt", "es": "/a.es.srt"}
        with mock.patch.object(sw, "swap", return_value="rate_limited"):
            self.assertFalse(sw.handle(t, p, r))
        t.tr.write_cooldown_until_next_quota_reset.assert_not_called()
        self.assertNotIn("tries", r)                                   # not counted against the title


class Decide(unittest.TestCase):
    def test_what_counts_as_bad(self):
        self.assertFalse(sw.bad("PASS", []))
        self.assertFalse(sw.bad("UNVERIFIABLE", ["only 3 usable windows"]))
        self.assertFalse(sw.bad("FAIL", ["only 6 of 7 windows have enough subtitle cues (missing dialogue or truncated)"]))
        self.assertTrue(sw.bad("FAIL", ["a usable window reads +3.3 s"]))
        self.assertTrue(sw.bad("FAIL", ["only 2 of 7 windows have enough subtitle cues", "last cue ends at 26% of the runtime"]))

    def test_next_step(self):
        ok, off = ["PASS", []], ["FAIL", ["a usable window reads +3.3 s"]]
        self.assertIsNone(sw.step({"en": ok, "es": ok}))
        self.assertEqual(sw.step({"en": off, "es": ok}), "english")        # even a good Spanish file: the English is wrong
        self.assertEqual(sw.step({"en": ok, "es": off}), "spanish")
        self.assertEqual(sw.step({"en": off, "es": off}), "english")        # never translate from a bad file
        self.assertIsNone(sw.step({"en": off, "es": off, "done": "english unresolved"}))
        self.assertIsNone(sw.step({}))                                      # could not be measured


class Translate(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.es = f"{self.d.name}/film.es.srt"
        with open(self.es, "w") as fh:
            fh.write("old")

    def tearDown(self):
        self.d.cleanup()

    def run_it(self, writes, measured=("PASS", [])):
        def call():
            if writes:
                with open(self.es, "w") as fh:
                    fh.write(writes)
            return "ok" if writes else "rate_limited"
        out = sw.swap(self.es, f"{self.d.name}/backups", call, lambda: list(measured))
        with open(self.es) as fh:
            return out, fh.read()

    def test_replaced_and_old_one_kept(self):
        self.assertEqual(self.run_it("new"), ("replaced", "new"))
        kept = [os.path.join(r, f) for r, _, fs in os.walk(f"{self.d.name}/backups") for f in fs]
        with open(kept[0]) as fh:
            self.assertEqual(fh.read(), "old")

    def test_quota_leaves_the_old_file_in_place(self):
        self.assertEqual(self.run_it(None), ("rate_limited", "old"))

    def test_a_translation_that_fails_the_check_is_undone(self):
        self.assertEqual(self.run_it("new", ("FAIL", ["a usable window reads +9 s"])), ("bad translation", "old"))

    def test_an_error_while_translating_restores_the_old_file(self):
        def boom():
            raise OSError("bazarr restarting")
        with self.assertRaises(OSError):
            sw.swap(self.es, f"{self.d.name}/backups", boom, None)
        with open(self.es) as fh:
            self.assertEqual(fh.read(), "old")


class Turn(unittest.TestCase):
    """The backlog lane holds its lock nearly all the time; it only steps aside when the want-lock file exists."""
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.want = f"{self.d.name}/want-lock"
        self.clock = 0

    def tearDown(self):
        self.d.cleanup()

    def wait(self, free_after):
        seen = []

        class Rep:
            LANE_LOCKS = ("new", "backlog")

            def acquire(_, *lanes):
                seen.append(os.path.exists(self.want))
                return "lock" if len(seen) > free_after else None

        def sleep(s):
            self.clock += s
        return sw.take_turn(Rep(), self.want, wait=60, sleep=sleep, now=lambda: self.clock), seen

    def test_asks_the_backlog_lane_to_step_aside_and_waits(self):
        lock, seen = self.wait(free_after=2)
        self.assertEqual((lock, seen[-1], os.path.exists(self.want)), ("lock", True, False))

    def test_gives_up_after_a_while_and_withdraws_the_request(self):
        lock, _ = self.wait(free_after=10 ** 6)
        self.assertEqual((lock, os.path.exists(self.want)), (None, False))


if __name__ == "__main__":
    unittest.main()
