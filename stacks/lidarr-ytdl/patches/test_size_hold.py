"""Scheduler holds very large albums for manual queueing. Runs the real
_scheduled_check with the app's I/O modules stubbed (they only exist in the image)."""
import os, sys, types, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

queued, notices, state = [], [], {"missing": [], "config": {}}


def stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m


class _Db:
    def get_db(self):
        return types.SimpleNamespace(execute=lambda *a: [])


stub("schedule")
stub("models", db=_Db(), get_history_album_ids_since=lambda t: set(),
     get_attempted_album_ids_since=lambda t: {99} if t == 0 else set(),
     get_queue=lambda: [], enqueue_album=queued.append)
stub("config", load_config=lambda: dict(state["config"]), retry_cooldown_seconds=lambda c: 100)
stub("lidarr", get_missing_albums=lambda: list(state["missing"]), lidarr_request=lambda *a, **k: [])
stub("notifications", send_notifications=lambda msg, **k: notices.append(k.get("embed_data", {})))
stub("processing", download_process={"active": False}, queue_lock=__import__("threading").Lock())

import scheduler


def alb(i, missing, title="T"):
    return {"id": i, "title": title, "missingTrackCount": missing,
            "artist": {"id": i, "artistName": "A%d" % i}}


class SizeHold(unittest.TestCase):
    def run_check(self, missing, **config):
        queued.clear(); notices.clear()
        getattr(scheduler, "_oversize_reported", set()).clear()
        state.update(missing=missing, config=config)
        scheduler._scheduled_check()

    def held_notices(self):
        return [n for n in notices if "large album" in n.get("title", "")]

    def test_album_over_100_missing_is_held_and_named(self):
        self.run_check([alb(1, 366, "Sessions"), alb(2, 12)])
        self.assertEqual(queued, [2])
        self.assertIn("A1 - Sessions (366 tracks)", self.held_notices()[0]["description"])

    def test_exactly_100_is_queued(self):
        self.run_check([alb(1, 100)])
        self.assertEqual(queued, [1])

    def test_announced_once(self):
        self.run_check([alb(1, 366)])
        notices.clear()
        scheduler._scheduled_check()
        self.assertEqual(self.held_notices(), [])

    def test_held_new_album_does_not_block_retries(self):
        # 99 was attempted before; the never-attempted album 1 is held
        self.run_check([alb(1, 366), alb(99, 3)])
        self.assertEqual(queued, [99])

    def test_held_albums_do_not_use_up_run_slots(self):
        self.run_check([alb(1, 366), alb(2, 5)], scheduler_max_albums=1)
        self.assertEqual(queued, [2])

    def test_limit_is_configurable_and_zero_disables(self):
        self.run_check([alb(1, 60)], scheduler_max_album_tracks=50)
        self.assertEqual(queued, [])
        self.run_check([alb(1, 366)], scheduler_max_album_tracks=0)
        self.assertEqual(queued, [1])


if __name__ == "__main__":
    unittest.main()
