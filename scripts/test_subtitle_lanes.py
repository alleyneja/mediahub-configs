"""Two-lane split (new downloads / backlog): locks, state isolation, recovery safety, back-off.
All paths are redirected to a temp dir; nothing here touches ~/subtitle-sweep."""
import importlib.util, json, os, shutil, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, file))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


enf = load("enf_lanes", "subtitle-enforce.py")
rep = enf.r        # the SAME module instance the enforce script uses, so patched lock paths and recover() apply to it


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._old = (dict(rep.LANE_LOCKS), enf.STATE_FILE, enf.PAUSE) if hasattr(rep, "LANE_LOCKS") else None
        if self._old:
            rep.LANE_LOCKS.update({"new": os.path.join(self.tmp, "lock"), "backlog": os.path.join(self.tmp, "lock-backlog")})
        enf.STATE_FILE = os.path.join(self.tmp, "enforce-state.json")
        enf.PAUSE = os.path.join(self.tmp, "PAUSE")
        self._want = enf.WANT
        enf.WANT = os.path.join(self.tmp, "want-lock")      # never the live ~/subtitle-sweep/want-lock

    def tearDown(self):
        enf.WANT = self._want
        if self._old:
            rep.LANE_LOCKS.clear(); rep.LANE_LOCKS.update(self._old[0])
        enf.STATE_FILE, enf.PAUSE = self._old[1:] if self._old else (enf.STATE_FILE, enf.PAUSE)
        shutil.rmtree(self.tmp, ignore_errors=True)


class LaneLocks(Sandbox):
    def test_different_lanes_can_run_at_once(self):
        a = rep.acquire("new")
        b = rep.acquire("backlog")
        self.assertIsNotNone(a); self.assertIsNotNone(b)
        a.release(); b.release()

    def test_same_lane_is_exclusive(self):
        a = rep.acquire("new")
        self.assertIsNone(rep.acquire("new"))
        a.release()
        c = rep.acquire("new"); self.assertIsNotNone(c); c.release()

    def test_all_lanes_waits_for_every_lane(self):
        a = rep.acquire("backlog")
        self.assertIsNone(rep.acquire("new", "backlog"))      # manual tools / spot take every lane
        a.release()
        both = rep.acquire("new", "backlog"); self.assertIsNotNone(both)
        self.assertIsNone(rep.acquire("new")); self.assertIsNone(rep.acquire("backlog"))
        both.release()

    def test_failed_acquire_leaves_nothing_held(self):
        a = rep.acquire("backlog")
        self.assertIsNone(rep.acquire("new", "backlog"))       # got "new", failed on "backlog": must give "new" back
        n = rep.acquire("new"); self.assertIsNotNone(n); n.release()
        a.release()


class RecoverySafety(Sandbox):
    """recover() puts a backup back when a run 'died' mid-title. With two lanes, the OTHER lane's in-flight title looks
    exactly like a dead run, so recovery may only run when no other lane is working."""
    def setUp(self):
        super().setUp()
        self.calls = 0
        self._rec = rep.recover
        rep.recover = lambda: setattr(self, "calls", self.calls + 1)

    def tearDown(self):
        rep.recover = self._rec
        super().tearDown()

    def test_recovery_skipped_while_other_lane_is_working(self):
        mine = rep.acquire("new")
        other = rep.acquire("backlog")                         # the backlog lane is mid-replacement
        self.assertFalse(rep.recover_if_idle(("new",)))
        self.assertEqual(self.calls, 0)
        other.release(); mine.release()

    def test_recovery_runs_when_other_lane_is_idle_and_gives_its_lock_back(self):
        mine = rep.acquire("new")
        self.assertTrue(rep.recover_if_idle(("new",)))
        self.assertEqual(self.calls, 1)
        free = rep.acquire("backlog")                          # must not stay locked afterwards
        self.assertIsNotNone(free)
        free.release(); mine.release()

    def test_a_lane_holding_everything_recovers(self):
        both = rep.acquire("new", "backlog")
        self.assertTrue(rep.recover_if_idle(("new", "backlog")))
        self.assertEqual(self.calls, 1)
        both.release()


class StateIsolation(Sandbox):
    """Both lanes read-modify-write ONE json file. A lane must write back only its own sections, or a lane holding a stale
    copy wipes the other lane's progress (handled lists are what stop an episode being redone)."""
    def setUp(self):
        super().setUp()
        self.base = {"since_ts": 1, "handled": ["m1"], "replaced": 0, "attempts": {}, "spot": [],
                     "tv": {"handled": ["t1"], "replaced": 0},
                     "backlog": {"enabled": True}, "backlog_tv": {"handled": ["eid:1"], "replaced": 0, "spot": []}}
        json.dump(self.base, open(enf.STATE_FILE, "w"))
        self._lane = enf.LANE if hasattr(enf, "LANE") else None

    def tearDown(self):
        if self._lane is not None:
            enf.LANE = self._lane
        super().tearDown()

    def disk(self):
        return json.load(open(enf.STATE_FILE))

    def test_new_lane_does_not_wipe_backlog_progress(self):
        stale = enf.load_state()                               # new lane loaded early
        other = enf.load_state(); other["backlog_tv"]["handled"].append("eid:2")
        enf.LANE = "backlog"; enf.save_state(other)            # backlog lane saved meanwhile
        stale["replaced"] = 5; stale["tv"]["handled"].append("t2")
        enf.LANE = "new"; enf.save_state(stale)                # new lane saves its stale copy
        d = self.disk()
        self.assertEqual(d["backlog_tv"]["handled"], ["eid:1", "eid:2"])
        self.assertEqual((d["replaced"], d["tv"]["handled"]), (5, ["t1", "t2"]))

    def test_backlog_lane_does_not_wipe_new_lane_progress(self):
        stale = enf.load_state()                               # backlog lane loaded early
        other = enf.load_state(); other["tv"]["handled"].append("t2"); other["handled"].append("m2")
        enf.LANE = "new"; enf.save_state(other)
        stale["backlog_tv"]["handled"].append("eid:2")
        enf.LANE = "backlog"; enf.save_state(stale)
        d = self.disk()
        self.assertEqual((d["handled"], d["tv"]["handled"]), (["m1", "m2"], ["t1", "t2"]))
        self.assertEqual(d["backlog_tv"]["handled"], ["eid:1", "eid:2"])

    def test_spot_list_is_merged_not_overwritten(self):
        a = enf.load_state(); b = enf.load_state()
        a["spot"].append("Movie A"); b["spot"].append("Movie B")
        enf.LANE = "new"; enf.save_state(a)
        enf.LANE = "backlog"; enf.save_state(b)                # the backlog digest also adds movie titles to the spot list
        self.assertEqual(sorted(self.disk()["spot"]), ["Movie A", "Movie B"])

    def test_all_lane_still_writes_everything(self):
        st = enf.load_state(); st["replaced"] = 9; st["backlog_tv"]["handled"] = ["eid:9"]; st["spot"] = []
        enf.LANE = "all"; enf.save_state(st)
        d = self.disk()
        self.assertEqual((d["replaced"], d["backlog_tv"]["handled"]), (9, ["eid:9"]))


class TickRouting(Sandbox):
    """tick(lane): "new" does only new-download work, "backlog" only the backlog lane, "all" (cron today) both, and each lane
    takes only its own lock so a long job in one never blocks the other."""
    def setUp(self):
        super().setUp()
        json.dump({"since_ts": 1, "handled": [], "replaced": 0, "attempts": {}, "spot": []}, open(enf.STATE_FILE, "w"))
        self.ran = []
        self._saved = (enf.new_downloads if hasattr(enf, "new_downloads") else None, enf.backlog_lane, rep.recover, enf.LANE)
        enf.new_downloads = lambda st, dry, look_back_h, t_tick: self.ran.append("new") or (0, 0, [])
        enf.backlog_lane = lambda st, dry, t_tick: self.ran.append("backlog")
        rep.recover = lambda: None

    def tearDown(self):
        enf.new_downloads, enf.backlog_lane, rep.recover, enf.LANE = self._saved
        super().tearDown()

    def test_each_lane_runs_only_its_own_work(self):
        enf.tick(False, lane="new");     self.assertEqual(self.ran, ["new"])
        self.ran.clear(); enf.tick(False, lane="backlog"); self.assertEqual(self.ran, ["backlog"])
        self.ran.clear(); enf.tick(False, lane="all");     self.assertEqual(self.ran, ["new", "backlog"])

    def test_a_busy_backlog_lane_does_not_stop_new_downloads(self):
        busy = rep.acquire("backlog")                          # a long backlog replacement is running
        enf.tick(False, lane="new")
        self.assertEqual(self.ran, ["new"])
        self.ran.clear(); enf.tick(False, lane="backlog")      # but a second backlog tick must skip
        self.assertEqual(self.ran, [])
        busy.release()

    def test_a_busy_new_lane_does_not_stop_the_backlog(self):
        busy = rep.acquire("new")                              # a long new-download job (e.g. a season pack) is running
        enf.tick(False, lane="backlog")
        self.assertEqual(self.ran, ["backlog"])
        busy.release()

    def test_locks_are_released_after_a_tick(self):
        enf.tick(False, lane="all")
        free = rep.acquire("new", "backlog"); self.assertIsNotNone(free); free.release()

    def test_state_is_saved_for_the_running_lane_only(self):
        enf.tick(False, lane="backlog")
        self.assertEqual(enf.LANE, "backlog")                  # save_state used the lane's merge rules


class IoBackoff(unittest.TestCase):
    PSI = ("some avg10=41.65 avg60=40.24 avg300=36.48 total=1\nfull avg10=33.94 avg60=32.65 avg300=29.49 total=2\n")

    def test_parse_reads_the_some_line(self):
        self.assertEqual(enf.parse_io_pressure(self.PSI), {"avg10": 41.65, "avg60": 40.24, "avg300": 36.48})

    def test_garbage_or_missing_reading_never_blocks_the_lane(self):
        self.assertIsNone(enf.parse_io_pressure(""))
        self.assertIsNone(enf.parse_io_pressure("nonsense"))
        self.assertFalse(enf.backlog_should_yield(None))

    def test_yield_only_when_pressure_is_sustained(self):
        hot = {"avg10": 90.0, "avg60": enf.IO_YIELD_AVG60 + 1, "avg300": 10.0}
        self.assertTrue(enf.backlog_should_yield(hot))
        spike = {"avg10": 99.0, "avg60": enf.IO_YIELD_AVG60 - 10, "avg300": 5.0}   # a short burst is not a reason to stop
        self.assertFalse(enf.backlog_should_yield(spike))


class BacklogLaneBehaviour(Sandbox):
    """What the backlog lane does inside a pass: back off on a busy disk, and in split mode leave movies to the other lane
    (movie progress lives in sections the backlog lane does not save)."""
    def setUp(self):
        super().setUp()
        self.calls = []
        self._saved = (enf.io_pressure, enf._load, enf.sweep, enf.post_digest, enf.LANE)
        enf.io_pressure = lambda: {"avg10": 5.0, "avg60": 5.0, "avg300": 5.0}
        enf._load = lambda *a: self.calls.append("tv-load") or (_ for _ in ()).throw(RuntimeError("stop here"))
        enf.sweep = lambda *a, **k: self.calls.append("movie-sweep")
        enf.post_digest = lambda *a, **k: None                 # never post to Discord from a test
        self.st = {"since_ts": 1, "handled": [], "replaced": 0, "attempts": {}, "spot": [], "backlog": {"enabled": True}}

    def tearDown(self):
        enf.io_pressure, enf._load, enf.sweep, enf.post_digest, enf.LANE = self._saved
        super().tearDown()

    def test_busy_disk_skips_the_whole_pass(self):
        enf.io_pressure = lambda: {"avg10": 90.0, "avg60": enf.IO_YIELD_AVG60 + 5, "avg300": 50.0}
        enf.backlog_lane(self.st, False, __import__("time").time())
        self.assertEqual(self.calls, [])

    def test_quiet_disk_runs_the_pass(self):
        enf.LANE = "all"
        enf.backlog_lane(self.st, False, __import__("time").time())
        self.assertIn("tv-load", self.calls)

    def test_split_mode_backlog_lane_does_not_sweep_movies(self):
        enf.LANE = "backlog"
        enf.backlog_lane(self.st, False, __import__("time").time())
        self.assertNotIn("movie-sweep", self.calls)

    def test_original_single_tick_still_sweeps_movies(self):
        enf.LANE = "all"
        enf.backlog_lane(self.st, False, __import__("time").time())
        self.assertIn("movie-sweep", self.calls)


class ManualToolsTakeEveryLane(Sandbox):
    """Manual runs, dry runs and --spot need the whole subtitle tree to themselves: they must refuse (or wait) while ANY lane is
    working. The real work is stubbed so a failing test can never reach live data."""
    def setUp(self):
        super().setUp()
        def boom(*a, **k):
            raise AssertionError("reached real work while a lane was busy")
        self._saved = (rep.LOCK, rep.ro_db, rep.find_movie, enf.tv_step, enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog, enf.tv_core, enf._load)
        rep.LOCK = os.path.join(self.tmp, "lock")              # the legacy path must not point at the live lock either
        rep.ro_db, rep.find_movie, enf.tv_step, enf.tv_core, enf._load = boom, boom, boom, boom, boom
        enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog = (lambda: []), (lambda: []), (lambda *a: [{'eid': 1, 'show': 'X', 'season': 1, 'episode': 1}])
        self.busy = rep.acquire("backlog")                      # a backlog replacement is running

    def tearDown(self):
        self.busy.release()
        rep.LOCK, rep.ro_db, rep.find_movie, enf.tv_step, enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog, enf.tv_core, enf._load = self._saved
        super().tearDown()

    def test_sweep_refuses(self):
        enf.sweep(1, 1)                                        # would reach rep.ro_db() if it only checked the new-lane lock

    def test_tv_dry_run_refuses(self):
        enf.tv_dry_run(1)

    def test_backlog_dry_run_refuses(self):
        enf.backlog_dry_run()

    def test_test_title_refuses(self):
        with self.assertRaises(SystemExit):
            enf.test_title("Some Movie")

    def test_spot_waits_instead_of_overwriting(self):
        slept = []
        old = enf.time.sleep
        enf.time.sleep = lambda n: (slept.append(n), self.busy.release())[0]   # the lane finishes while --spot is waiting
        try:
            enf.spot("Nothing Matches This", "good")
        except SystemExit:
            pass
        finally:
            enf.time.sleep = old
        self.assertTrue(slept)                                 # it did wait for the busy lane first


class CommandLine(unittest.TestCase):
    def run_main(self, *argv):
        seen, old_tick, old_argv = [], enf.tick, enf.sys.argv
        enf.tick = lambda dry, look_back_h=0, lane="all", loop=False: seen.append(lane)
        enf.sys.argv = ["subtitle-enforce.py", *argv]
        try:
            enf.main()
        finally:
            enf.tick, enf.sys.argv = old_tick, old_argv
        return seen

    def test_default_is_the_original_single_tick(self):
        self.assertEqual(self.run_main(), ["all"])             # cron today keeps working unchanged

    def test_lane_option(self):
        self.assertEqual(self.run_main("--lane", "new"), ["new"])
        self.assertEqual(self.run_main("--lane", "backlog"), ["backlog"])

    def test_unknown_lane_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.run_main("--lane", "sideways")


class NewLaneOrder(unittest.TestCase):
    """New episodes are what people are about to watch; the movie step can run for an hour or more (up to 5 titles at ~25 min).
    TV goes first so it is never stuck behind movie work."""
    def test_tv_before_movies(self):
        order, saved = [], (getattr(enf, "tv_step", None), getattr(enf, "movie_step", None))
        def never(*a, **k):
            raise AssertionError("a test must never start the real gate")
        old_run, enf.subprocess.run = enf.subprocess.run, never
        self.addCleanup(setattr, enf.subprocess, "run", old_run)
        enf.tv_step = lambda st, dry: order.append("tv")
        enf.movie_step = lambda st, dry, look_back_h: order.append("movie") or (2, 7, ["flag"])
        try:
            res = enf.new_downloads({"tv": {"enabled": True}}, False, 0, 0)
        finally:
            enf.tv_step, enf.movie_step = saved
        self.assertEqual(order, ["tv", "movie"])
        self.assertEqual(res, (2, 7, ["flag"]))                # the movie step's numbers still reach the tick's log line


class BacklogStatus(Sandbox):
    """backlog_lane() reports what happened so the loop knows whether to go straight on or wait."""
    def setUp(self):
        super().setUp()
        self._saved = (enf.io_pressure, enf._load, enf.sweep, enf.post_digest, enf.LANE, enf.tv_core, enf.tv_backlog_items,
                       enf.watch_shows, enf.order_tv_backlog)
        enf.io_pressure = lambda: {"avg10": 5.0, "avg60": 5.0, "avg300": 5.0}
        enf.sweep = lambda *a, **k: None
        enf.post_digest = lambda *a, **k: None
        enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog = (lambda: []), (lambda: []), (lambda *a: [])
        enf.LANE = "backlog"
        self.st = {"since_ts": 1, "handled": [], "replaced": 0, "attempts": {}, "spot": [], "backlog": {"enabled": True}}

    def tearDown(self):
        (enf.io_pressure, enf._load, enf.sweep, enf.post_digest, enf.LANE, enf.tv_core, enf.tv_backlog_items,
         enf.watch_shows, enf.order_tv_backlog) = self._saved
        super().tearDown()

    def run_lane(self):
        return enf.backlog_lane(self.st, False, __import__("time").time())

    def test_worked_when_episodes_were_measured(self):
        enf._load = lambda *a: type("TV", (), {"rep": None})()
        enf.tv_core = lambda *a, **k: (3, 1)
        self.assertEqual(self.run_lane(), "worked")

    def test_idle_when_nothing_was_measured(self):
        enf._load = lambda *a: type("TV", (), {"rep": None})()
        enf.tv_core = lambda *a, **k: (0, 0)
        self.assertEqual(self.run_lane(), "idle")

    def test_a_failing_pass_counts_as_idle_so_the_loop_does_not_spin(self):
        enf._load = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
        self.assertEqual(self.run_lane(), "idle")

    def test_busy_disk_is_reported_as_yield(self):
        enf.io_pressure = lambda: {"avg10": 90.0, "avg60": enf.IO_YIELD_AVG60 + 5, "avg300": 50.0}
        self.assertEqual(self.run_lane(), "yield")

    def test_disabled_lane_is_off(self):
        self.st["backlog"]["enabled"] = False
        self.assertEqual(self.run_lane(), "off")


class BacklogLoop(Sandbox):
    """The backlog lane used to do one pass per 15-minute cron fire and then sit idle until the next one (~25% of the time).
    The loop starts the next pass straight away while there is work, and waits only when there is none or the disk is busy."""
    def setUp(self):
        super().setUp()
        self.clock = [0.0]; self.sleeps = []; self.statuses = []; self.passes = 0

    def fake_pass(self, advance=300):
        def run():
            self.passes += 1
            self.clock[0] += advance
            return self.statuses.pop(0) if self.statuses else "worked"
        return run

    def go(self, max_s=3600, advance=300):
        return enf.backlog_loop(self.fake_pass(advance), sleep=lambda n: (self.sleeps.append(n), self.clock.__setitem__(0, self.clock[0] + n))[0],
                                now=lambda: self.clock[0], max_s=max_s)

    def test_passes_run_back_to_back_while_there_is_work(self):
        self.statuses = ["worked"] * 5
        self.go(max_s=1500)                                    # 5 passes of 300 s fill the 1500 s allowance
        self.assertEqual(self.passes, 5)
        self.assertEqual(self.sleeps, [])                      # no idle gap between passes

    def test_it_waits_after_yield_idle_or_skipped_not_after_work(self):
        self.statuses = ["worked", "yield", "idle", "skipped", "worked"]
        self.go(max_s=100000)
        self.assertEqual(len(self.sleeps), 3)
        self.assertTrue(all(n >= 30 for n in self.sleeps))     # a real pause, never a hot spin

    def test_stops_when_the_time_allowance_is_used_so_cron_can_relaunch(self):
        self.go(max_s=1000)
        self.assertEqual(self.passes, 4)                       # 0, 300, 600, 900 started; 1200 > 1000 stops it

    def test_stops_on_pause_before_starting_another_pass(self):
        open(enf.PAUSE, "w").write("spot-check was bad")
        self.go()
        self.assertEqual(self.passes, 0)

    def test_steps_aside_when_a_manual_tool_is_waiting(self):
        open(enf.WANT, "w").write("")
        self.go()
        self.assertEqual(self.passes, 0)                       # lets go of the lock so --spot can take it


class ManualToolHandoff(Sandbox):
    def test_spot_announces_it_is_waiting_and_cleans_up(self):
        busy = rep.acquire("backlog")
        seen = []
        old = enf.time.sleep
        def fake_sleep(n):
            seen.append(os.path.exists(enf.WANT)); busy.release()
        enf.time.sleep = fake_sleep
        try:
            enf.spot("Nothing Matches This", "good")
        except SystemExit:
            pass
        finally:
            enf.time.sleep = old
        self.assertEqual(seen, [True])                         # the loop could see the request while --spot waited
        self.assertFalse(os.path.exists(enf.WANT))             # and it is gone afterwards


class LoopFlag(unittest.TestCase):
    def test_loop_flag_reaches_tick(self):
        seen, old_tick, old_argv = [], enf.tick, enf.sys.argv
        enf.tick = lambda dry, look_back_h=0, lane="all", loop=False: seen.append((lane, loop))
        try:
            for argv in ([], ["--lane", "backlog"], ["--lane", "backlog", "--loop"]):
                enf.sys.argv = ["subtitle-enforce.py", *argv]; enf.main()
        finally:
            enf.tick, enf.sys.argv = old_tick, old_argv
        self.assertEqual(seen, [("all", False), ("backlog", False), ("backlog", True)])   # off unless asked for


if __name__ == "__main__":
    unittest.main()
