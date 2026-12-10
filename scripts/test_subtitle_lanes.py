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
            rep.LANE_LOCKS.update({"new": os.path.join(self.tmp, "lock"), "backlog": os.path.join(self.tmp, "lock-backlog"),
                                   "tv": os.path.join(self.tmp, "lock-tv")})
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


class LiveLockTable(unittest.TestCase):
    """The Sandbox adds its own tv lock, which would hide a missing entry in the REAL table."""
    def test_three_lanes_each_with_their_own_lock_file(self):
        self.assertEqual(sorted(rep.LANE_LOCKS), ["backlog", "new", "tv"])
        self.assertEqual(len(set(rep.LANE_LOCKS.values())), 3)


class TvLaneLock(Sandbox):
    def test_tv_lock_is_independent_of_the_other_two(self):
        a, b, c = rep.acquire("tv"), rep.acquire("new"), rep.acquire("backlog")
        self.assertTrue(a and b and c)
        for x in (a, b, c): x.release()

    def test_manual_tools_wait_for_the_tv_lane_too(self):
        a = rep.acquire("tv")
        self.assertIsNone(rep.acquire(*rep.LANE_LOCKS))
        a.release()
        every = rep.acquire(*rep.LANE_LOCKS); self.assertIsNotNone(every)
        self.assertIsNone(rep.acquire("tv"))
        every.release()

    def test_recovery_leaves_alone_while_the_tv_lane_is_mid_replacement(self):
        a = rep.acquire("tv")
        self.assertFalse(rep.recover_if_idle(("new",)))        # restoring "the original" now would undo the tv lane's in-flight work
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
        stale["replaced"] = 5; stale["handled"].append("m2")
        enf.LANE = "new"; enf.save_state(stale)                # movie lane saves its stale copy
        d = self.disk()
        self.assertEqual(d["backlog_tv"]["handled"], ["eid:1", "eid:2"])
        self.assertEqual((d["replaced"], d["handled"]), (5, ["m1", "m2"]))

    def test_backlog_lane_does_not_wipe_new_lane_progress(self):
        stale = enf.load_state()                               # backlog lane loaded early
        other = enf.load_state(); other["tv"]["handled"].append("t2"); other["handled"].append("m2")
        enf.LANE = "tv"; enf.save_state(other)                 # the tv lane owns "tv"...
        enf.LANE = "new"; enf.save_state(other)                # ...the movie lane owns the movie keys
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

    def test_tv_lane_writes_only_its_own_section(self):
        stale = enf.load_state()                               # tv lane loaded early
        other = enf.load_state(); other["handled"].append("m2"); other["backlog_tv"]["handled"].append("eid:2")
        enf.LANE = "new"; enf.save_state(other)                # the movie lane saved meanwhile...
        enf.LANE = "backlog"; enf.save_state(other)            # ...and so did the backlog
        stale["tv"]["handled"].append("t2"); stale["replaced"] = 99
        enf.LANE = "tv"; enf.save_state(stale)
        d = self.disk()
        self.assertEqual(d["tv"]["handled"], ["t1", "t2"])
        self.assertEqual(d["handled"], ["m1", "m2"]); self.assertEqual(d["replaced"], 0)   # movie keys untouched by the tv lane
        self.assertEqual(d["backlog_tv"]["handled"], ["eid:1", "eid:2"])

    def test_movie_lane_no_longer_writes_tv_progress(self):
        stale = enf.load_state()                               # movie lane loaded early
        other = enf.load_state(); other["tv"]["handled"].append("t2")
        enf.LANE = "tv"; enf.save_state(other)
        stale["handled"].append("m2"); stale["tv"]["handled"] = ["old"]
        enf.LANE = "new"; enf.save_state(stale)
        d = self.disk()
        self.assertEqual(d["tv"]["handled"], ["t1", "t2"])     # the stale copy did not wipe the tv lane
        self.assertEqual(d["handled"], ["m1", "m2"])

    def test_all_lane_still_writes_everything(self):
        st = enf.load_state(); st["replaced"] = 9; st["backlog_tv"]["handled"] = ["eid:9"]; st["spot"] = []
        enf.LANE = "all"; enf.save_state(st)
        d = self.disk()
        self.assertEqual((d["replaced"], d["backlog_tv"]["handled"]), (9, ["eid:9"]))


class TickRouting(Sandbox):
    """tick(lane): "new" does only the movie work, "tv" only new-download TV, "backlog" only the backlog; "all" runs all three, TV first.
    Each lane takes only its own lock so a long job in one never blocks the others (a movie hunt can hold the new lane for an hour)."""
    def setUp(self):
        super().setUp()
        json.dump({"since_ts": 1, "handled": [], "replaced": 0, "attempts": {}, "spot": []}, open(enf.STATE_FILE, "w"))
        self.ran = []
        self._saved = (enf.movie_step, enf.tv_step, enf.backlog_lane, rep.recover, enf.LANE)
        enf.movie_step = lambda st, dry, look_back_h: self.ran.append("new") or (0, 0, [])
        enf.tv_step = lambda st, dry, look_back_h=0: self.ran.append("tv")
        enf.backlog_lane = lambda st, dry, t_tick: self.ran.append("backlog")
        rep.recover = lambda: None

    def tearDown(self):
        enf.movie_step, enf.tv_step, enf.backlog_lane, rep.recover, enf.LANE = self._saved
        super().tearDown()

    def test_each_lane_runs_only_its_own_work(self):
        for lane in ("new", "tv", "backlog"):
            self.ran.clear(); enf.tick(False, lane=lane); self.assertEqual(self.ran, [lane])

    def test_all_runs_everything_with_tv_before_movies(self):
        enf.tick(False, lane="all")
        self.assertEqual(self.ran, ["tv", "new", "backlog"])    # new episodes are what people are about to watch

    def test_a_busy_backlog_lane_does_not_stop_new_downloads(self):
        busy = rep.acquire("backlog")                          # a long backlog replacement is running
        enf.tick(False, lane="new"); enf.tick(False, lane="tv")
        self.assertEqual(self.ran, ["new", "tv"])
        self.ran.clear(); enf.tick(False, lane="backlog")      # but a second backlog tick must skip
        self.assertEqual(self.ran, [])
        busy.release()

    def test_a_long_movie_hunt_does_not_stop_new_tv(self):
        busy = rep.acquire("new")                              # a movie hunt is running (up to an hour)
        enf.tick(False, lane="tv"); enf.tick(False, lane="backlog")
        self.assertEqual(self.ran, ["tv", "backlog"])          # TV is no longer stuck behind it
        busy.release()

    def test_a_busy_tv_lane_does_not_stop_movies_or_backlog(self):
        busy = rep.acquire("tv")
        enf.tick(False, lane="new"); enf.tick(False, lane="backlog")
        self.assertEqual(self.ran, ["new", "backlog"])
        self.ran.clear(); enf.tick(False, lane="tv")           # a second tv tick must skip
        self.assertEqual(self.ran, [])
        busy.release()

    def test_locks_are_released_after_a_tick(self):
        for lane in ("all", "tv", "new", "backlog"):
            enf.tick(False, lane=lane)
        free = rep.acquire(*rep.LANE_LOCKS); self.assertIsNotNone(free); free.release()

    def test_state_is_saved_for_the_running_lane_only(self):
        enf.tick(False, lane="tv")
        self.assertEqual(enf.LANE, "tv")                       # save_state used the lane's merge rules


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
    BUSY = "backlog"

    def setUp(self):
        super().setUp()
        def boom(*a, **k):
            raise AssertionError("reached real work while a lane was busy")
        self._saved = (rep.LOCK, rep.ro_db, rep.find_movie, enf.tv_step, enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog, enf.tv_core, enf._load)
        rep.LOCK = os.path.join(self.tmp, "lock")              # the legacy path must not point at the live lock either
        rep.ro_db, rep.find_movie, enf.tv_step, enf.tv_core, enf._load = boom, boom, boom, boom, boom
        enf.tv_backlog_items, enf.watch_shows, enf.order_tv_backlog = (lambda: []), (lambda: []), (lambda *a: [{'eid': 1, 'show': 'X', 'season': 1, 'episode': 1}])
        self.busy = rep.acquire(self.BUSY)                      # a replacement is running in this lane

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


class ManualToolsTakeEveryLaneTv(ManualToolsTakeEveryLane):
    """Same guarantees while the new TV lane is the one that is busy."""
    BUSY = "tv"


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
        self.assertEqual(self.run_main("--lane", "tv"), ["tv"])

    def test_unknown_lane_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.run_main("--lane", "sideways")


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


class SeedHandoff(Sandbox):
    """--seed-unresolved takes every lane. With the backlog loop running nearly all the time it never got the locks (Dec 9: gave up
    after 3 h), so like --spot it must ask the loop to step aside while it waits."""
    def test_seed_announces_it_is_waiting_and_cleans_up(self):
        ledger = os.path.join(self.tmp, "ledger.jsonl"); open(ledger, "w").close()
        old_ledger, rep.LEDGER = rep.LEDGER, ledger
        json.dump({"since_ts": 1, "handled": [], "replaced": 0, "attempts": {}, "spot": []}, open(enf.STATE_FILE, "w"))
        busy = rep.acquire("backlog")
        seen, old_sleep = [], enf.time.sleep
        def fake_sleep(n):
            seen.append(os.path.exists(enf.WANT)); busy.release()
        enf.time.sleep = fake_sleep
        try:
            enf.seed_unresolved_cli()
        finally:
            enf.time.sleep, rep.LEDGER = old_sleep, old_ledger
        self.assertEqual(seen, [True])                     # the loop could see the request while the seeding waited
        self.assertFalse(os.path.exists(enf.WANT))         # and it is gone afterwards
        self.assertIn("unresolved", json.load(open(enf.STATE_FILE)))   # and it did run, not just give up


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


class UnresolvedMemory(Sandbox):
    """A failed attempt puts the ORIGINAL subtitle back, which changes its modified time. The old "already handled" key included
    that time, so every failed title looked brand new and was retried (one movie 8 times; ~230 repeat attempts, ~80 hours).
    Now a failure is remembered by the subtitle's CONTENT for UNRESOLVED_COOLDOWN_DAYS."""
    def setUp(self):
        super().setUp()
        self.sub = os.path.join(self.tmp, "Movie (2000).en.srt")
        open(self.sub, "w").write("1\n00:00:01,000 --> 00:00:02,000\nhello\n")
        self.posted, self.ledgered, self.processed = [], [], []
        self._saved = (enf.say, enf.method_of, rep.ledger, getattr(rep, "process", None))
        enf.say = lambda msg, quiet=False: self.posted.append(msg)          # never post to Discord from a test
        enf.method_of = lambda title, since: ("test", "/backup")
        rep.ledger = lambda row: self.ledgered.append(row)                  # never write the live ledger
        self.outcome = "unresolved"
        rep.process = lambda m, *a: self.processed.append(m["title"]) or self.outcome
        self.movie = {"title": "Movie", "sub": self.sub, "video": "/v.mkv"}
        self.st = {"handled": [], "replaced": 0, "attempts": {}, "spot": []}

    def tearDown(self):
        enf.say, enf.method_of, rep.ledger = self._saved[:3]
        if self._saved[3] is not None:
            rep.process = self._saved[3]
        super().tearDown()

    def test_key_survives_a_restore_but_not_new_content(self):
        k1 = enf.content_key(self.sub)
        os.utime(self.sub, (1, 1))                                          # what restoring the original does
        self.assertEqual(enf.content_key(self.sub), k1)
        open(self.sub, "w").write("a different subtitle\n")
        self.assertNotEqual(enf.content_key(self.sub), k1)
        self.assertIsNone(enf.content_key(os.path.join(self.tmp, "missing.srt")))

    def test_failed_title_is_not_retried_after_the_original_is_restored(self):
        self.assertEqual(enf.do_replace(self.st, self.movie, "k"), "done")  # first try runs and ends unresolved
        self.assertEqual(self.processed, ["Movie"])
        os.utime(self.sub, (5, 5))                                          # restore changed the modified time
        self.assertEqual(enf.do_replace(self.st, self.movie, "k2"), "noop") # remembered: skipped, row gets marked handled
        self.assertEqual(self.processed, ["Movie"])                         # the expensive tool was NOT called again

    def test_a_different_subtitle_gets_a_fresh_try(self):
        enf.do_replace(self.st, self.movie, "k")
        open(self.sub, "w").write("Bazarr downloaded something new\n")
        enf.do_replace(self.st, self.movie, "k2")
        self.assertEqual(self.processed, ["Movie", "Movie"])

    def test_cooldown_expires(self):
        enf.do_replace(self.st, self.movie, "k")
        key = enf.content_key(self.sub)
        self.st["unresolved"][key] -= (enf.UNRESOLVED_COOLDOWN_DAYS + 1) * 86400
        enf.do_replace(self.st, self.movie, "k2")
        self.assertEqual(self.processed, ["Movie", "Movie"])

    def test_a_replaced_title_is_not_remembered_as_failed(self):
        self.outcome = "replaced"
        enf.do_replace(self.st, self.movie, "k")
        self.assertEqual(self.st.get("unresolved", {}), {})

    def test_manual_retry_bypasses_the_memory(self):
        enf.do_replace(self.st, self.movie, "k")
        enf.do_replace(self.st, self.movie, "k2", retry=True)              # Jay asked for it by hand
        self.assertEqual(self.processed, ["Movie", "Movie"])

    def test_old_entries_are_pruned_so_the_state_does_not_grow(self):
        store = {"gone|sha1:x": 1.0}
        enf.note_unresolved(store, self.sub, now=1_000_000_000.0 + enf.UNRESOLVED_COOLDOWN_DAYS * 86400 * 2)
        self.assertNotIn("gone|sha1:x", store)
        self.assertEqual(len(store), 1)

    def test_tv_episodes_get_the_same_memory(self):
        tv = type("TV", (), {"process": lambda self_, m, dry: self.processed.append(m["title"]) or "unresolved"})()
        tvs = {"handled": [], "replaced": 0, "attempts": {}, "spot": [], "day_count": 0}
        ep = {"title": "Show S01E01", "sub": self.sub}
        self.assertEqual(enf.do_replace_tv(tvs, tv, ep, "k"), "done")
        os.utime(self.sub, (9, 9))
        self.assertEqual(enf.do_replace_tv(tvs, tv, ep, "k2"), "noop")
        self.assertEqual(self.processed, ["Show S01E01"])


class SeedFromHistory(Sandbox):
    """One-off: titles that already failed before this fix are not in the memory, and each would get one more ~21-minute try.
    Seed it from the ledger so they do not."""
    def test_seed_marks_titles_whose_latest_outcome_is_unresolved(self):
        a = os.path.join(self.tmp, "A (2001).en.srt"); b = os.path.join(self.tmp, "B (2002).en.srt")
        open(a, "w").write("a"); open(b, "w").write("b")
        ledger = [
            {"title": "A", "event": "enforce", "outcome": "unresolved", "ts": 100.0},
            {"title": "B", "event": "enforce", "outcome": "unresolved", "ts": 100.0},
            {"title": "B", "event": "enforce", "outcome": "replaced", "ts": 200.0},       # fixed later: must NOT be remembered
            {"title": "Show S01E01", "kind": "episode", "event": "enforce", "outcome": "unresolved", "ts": 100.0},   # TV is not seeded
            {"title": "A", "event": "recovered", "ts": 300.0},
        ]
        subs = {"A": {"title": "A", "sub": a}, "B": {"title": "B", "sub": b}}
        st = {}
        n = enf.seed_unresolved(st, ledger, lambda title: subs.get(title), now=1_000.0)
        self.assertEqual(n, 1)
        self.assertEqual(list(st["unresolved"]), [enf.content_key(a)])
        self.assertEqual(st["unresolved"][enf.content_key(a)], 100.0)           # keeps the real time, so the cooldown counts from then

    def test_seed_reads_the_real_ledger_timestamp_format(self):
        """The ledger writes enforce rows with ts as TEXT ("2026-11-15T19:30:15", local time), not a number. The first live run crashed on it."""
        a = os.path.join(self.tmp, "A (2001).en.srt"); open(a, "w").write("a")
        when = enf.datetime.datetime(2026, 12, 1, 12, 0, 0)
        ledger = [{"title": "A", "event": "enforce", "outcome": "unresolved", "how": "x", "ts": when.isoformat(timespec="seconds")}]
        st = {}
        n = enf.seed_unresolved(st, ledger, lambda t: {"title": t, "sub": a}, now=when.timestamp() + 86400)
        self.assertEqual(n, 1)
        self.assertEqual(st["unresolved"][enf.content_key(a)], when.timestamp())          # the real failure time, so the cooldown counts from then

    def test_seed_ignores_rows_with_no_usable_time(self):
        a = os.path.join(self.tmp, "A (2001).en.srt"); open(a, "w").write("a")
        ledger = [{"title": "A", "event": "enforce", "outcome": "unresolved", "ts": "not a date"}]
        self.assertEqual(enf.seed_unresolved({}, ledger, lambda t: {"title": t, "sub": a}, now=1e9), 0)

    def test_seed_skips_titles_it_cannot_find_or_whose_sub_is_gone(self):
        ledger = [{"title": "Gone", "event": "enforce", "outcome": "unresolved", "ts": 1.0},
                  {"title": "Nosub", "event": "enforce", "outcome": "unresolved", "ts": 1.0}]
        subs = {"Nosub": {"title": "Nosub", "sub": os.path.join(self.tmp, "none.srt")}}
        st = {}
        self.assertEqual(enf.seed_unresolved(st, ledger, lambda t: subs.get(t), now=2.0), 0)

    def test_seed_flag_exists(self):
        seen, old, argv = [], enf.seed_unresolved_cli, enf.sys.argv
        enf.seed_unresolved_cli = lambda: seen.append(1)
        enf.sys.argv = ["subtitle-enforce.py", "--seed-unresolved"]
        try:
            enf.main()
        finally:
            enf.seed_unresolved_cli, enf.sys.argv = old, argv
        self.assertEqual(seen, [1])


if __name__ == "__main__":
    unittest.main()
