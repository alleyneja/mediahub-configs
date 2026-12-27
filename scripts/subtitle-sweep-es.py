#!/usr/bin/env python3
"""Check English and Spanish timing on repaired titles whose Spanish file predates the repair, and fix what is off.

  subtitle-sweep-es.py build    list the titles into ~/subtitle-sweep/es-sweep/pool.json
  subtitle-sweep-es.py run      check and fix them one at a time; resumable. `touch ~/subtitle-sweep/es-sweep/PAUSE` stops it.
  subtitle-sweep-es.py status   counts so far

Bad English goes through the normal replace tool. Bad Spanish is then translated again from the good English by
Bazarr (Gemini, 500 requests a day); the old file is kept under es-sweep/backups and put back if anything goes wrong.
"""
import collections, datetime, fcntl, importlib.util, json, os, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, path):
    s = importlib.util.spec_from_file_location(name, os.path.join(HERE, path))
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
    return m


gate = load("gate", "subtitle-gate.py")
ROOT = os.path.expanduser("~/subtitle-sweep/es-sweep")
POOL, RESULTS, PAUSE, BACKUPS = f"{ROOT}/pool.json", f"{ROOT}/results.json", f"{ROOT}/PAUSE", f"{ROOT}/backups"
container = lambda p: p.replace("/mnt/media/", "/data/", 1)


def bad(state, why):
    """Timing is off. A file that only has too few lines in one window is left alone."""
    return state == "FAIL" and not (len(why) == 1 and "windows have enough subtitle cues" in why[0])


def step(r):
    """What is left to do for a checked title: "english", "spanish" or None."""
    if r.get("done") or "en" not in r or "es" not in r:
        return None
    if bad(*r["en"]):
        return "english"
    return "spanish" if bad(*r["es"]) else None


def swap(es, backups, translate, check):
    """Move the old Spanish file aside, translate, check the new one. Anything but a good new file puts the old one back."""
    keep = os.path.join(backups, datetime.date.today().isoformat(), es.lstrip("/"))
    os.makedirs(os.path.dirname(keep), exist_ok=True)
    shutil.copy2(es, keep)
    os.remove(es)                      # Bazarr writes the same name; the wait below is for it to appear
    good = False
    try:
        out = translate()
        if out != "ok":
            return out
        if bad(*check()):
            return "bad translation"
        good = True
        return "replaced"
    finally:
        if not good:
            shutil.copy2(keep, es)


def take_turn(rep, want, wait=1800, sleep=time.sleep, now=time.time):
    """Every lane lock, or None. The backlog --loop holds its lock nearly all the time and only lets go between passes
    when `want` exists, so ask and wait; a single try would hardly ever succeed."""
    start = now()
    os.makedirs(os.path.dirname(want), exist_ok=True)
    open(want, "w").close()
    try:
        while True:
            lock = rep.acquire(*rep.LANE_LOCKS)
            if lock or now() - start >= wait:
                return lock
            sleep(10)
    finally:
        if os.path.exists(want):
            os.remove(want)


def build():
    paths = set()
    for line in open(os.path.expanduser("~/subtitle-sweep/ledger.jsonl")):
        r = json.loads(line)
        if r.get("event") == "candidate" and r.get("state") == "PASS" and r.get("path"):
            paths.add(gate.host_path(r["path"]))
    pool = []
    for en in sorted(paths):
        for suffix in (".en.srt", ".en.hi.srt"):
            if en.endswith(suffix) and os.path.exists(en):
                stem = en[:-len(suffix)]
                es = [stem + x for x in (".es.srt", ".es.hi.srt") if os.path.exists(stem + x)]
                video = [stem + x for x in (".mkv", ".mp4", ".m4v", ".avi") if os.path.exists(stem + x)]
                if es and video and os.path.getmtime(es[0]) < os.path.getmtime(en):
                    pool.append({"en": en, "es": es[0], "video": video[0]})
    pool = list({p["video"]: p for p in pool}.values())
    pool.sort(key=lambda p: (not p["video"].startswith("/mnt/media/movies/"), p["video"]))
    save(POOL, pool)
    print(f"{len(pool)} titles")


def save(path, data):
    os.makedirs(ROOT, exist_ok=True)
    with open(path + ".tmp", "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(path + ".tmp", path)


def read(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as fh:
        return json.load(fh)


class Tools:
    """The live side: Bazarr, the replace tools and the translator."""
    def __init__(self):
        self.rep = load("rep", "subtitle-replace.py")
        self.tv = load("tv", "subtitle-replace-tv.py")
        self.tr = load("tr", "../stacks/arr-stack/scripts/bazarr-translate-missing-es.py")
        self.want = load("enforce", "subtitle-enforce.py").WANT

    def row(self, video):
        """(kind, id, series id, title) from Bazarr, or None."""
        db, v = self.rep.ro_db(), container(video)
        m = db.execute("select radarrId, title from table_movies where path=?", (v,)).fetchone()
        if m:
            return "movie", m[0], None, m[1]
        e = db.execute("select e.sonarrEpisodeId, e.sonarrSeriesId, s.title, e.season, e.episode from table_episodes e "
                       "join table_shows s on s.sonarrSeriesId=e.sonarrSeriesId where e.path=?", (v,)).fetchone()
        return ("episode", e[0], e[1], f"{e[2]} S{e[3]:02d}E{e[4]:02d}") if e else None

    def judge(self, video, sub, rec):
        if not video.startswith("/mnt/media/tv/"):
            return list(gate.judge(rec))
        with open(sub, encoding="utf-8", errors="replace") as fh:
            return list(self.tv.judge_tv(rec, self.tv.overlap_share(fh.read())))

    def measure(self, video, subs):
        items = [{"sub_c": container(s), "video_c": container(video), "sub": s} for s in subs]
        recs = gate.measure(items)
        return [self.judge(video, s, recs[s]) if s in recs else None for s in subs]

    def guard(self, video, kind, title):
        """Raises SystemExit while this film or show is being watched."""
        if kind == "movie":
            self.rep.CURRENT_VIDEO = os.path.basename(video)
            self.rep.guard()
        else:
            self.tv.CURRENT_SHOW, self.tv.CURRENT_VIDEO = title.rsplit(" S", 1)[0], os.path.basename(video)
            self.tv.guard()

    def fix_english(self, video):
        kind, item, series, title = self.row(video)
        lock = take_turn(self.rep, self.want)
        if lock is None:
            return "locked"
        try:
            self.rep.recover()
            if kind == "movie":
                m = self.rep._movie(item, title, container(video))
                return self.rep.process(m, False, False)
            return self.tv.process(self.tv.find_episode(title), False)
        finally:
            lock.release()

    def translate(self, p):
        kind, item, series, title = self.row(p["video"])
        hi = p["es"].endswith(".hi.srt")
        data = {"action": "translate", "language": "es", "path": container(p["en"]), "type": kind, "id": item,
                "forced": "False", "hi": "True" if hi else "False"}
        if series:
            data["seriesid"] = series
        asked = datetime.datetime.now(datetime.timezone.utc)
        if self.tr.api_patch(data) != "204":
            return "translate refused"
        for _ in range(60):
            time.sleep(8)
            if os.path.exists(p["es"]) and os.path.getsize(p["es"]):
                time.sleep(8)          # let the write finish
                return "ok"
            category, _snippet = self.tr.classify_bazarr_log_error_since(asked, container(p["en"]))
            if category:
                return category
        return "timeout"

    def quota_out(self):
        until = self.tr.read_cooldown_until()
        return bool(until and datetime.datetime.now(datetime.timezone.utc) < until)


def handle(t, p, r):
    """One step for one title. Updates r; returns False if it has to wait (being watched, locked, quota)."""
    what = step(r)
    kind, _, _, title = t.row(p["video"])
    try:
        t.guard(p["video"], kind, title)
        if what == "english":
            out = t.fix_english(p["video"])
            if out == "locked":
                return False
            p["en"] = next((x for x in (p["en"], p["en"].replace(".en.hi.srt", ".en.srt"), p["en"].replace(".en.srt", ".en.hi.srt"))
                            if os.path.exists(x)), p["en"])
            en, es = t.measure(p["video"], [p["en"], p["es"]])
            r.update({k: v for k, v in (("en", en), ("es", es)) if v})
            r["english"] = out or "already passes"
            if not en or bad(*en):
                r["done"] = "english unresolved"
        else:
            if t.quota_out():
                return False
            out = swap(p["es"], BACKUPS, lambda: t.translate(p), lambda: t.measure(p["video"], [p["es"]])[0] or ["FAIL", ["not measured"]])
            if out == "rate_limited":
                # Gemini's free tier allows 15 requests a MINUTE (#118): one 429 is not "the day's quota is gone", so do not write the
                # day-long cooldown here (it also blocked the translate cron). The next 15-minute tick tries again; the cron script
                # sets the cooldown itself after 3 rate limits in a row.
                print(f"{title}: rate limited; will try again next tick", flush=True)
                return False
            r["tries"] = r.get("tries", 0) + 1
            if out == "replaced" or r["tries"] >= 2:
                r["done"] = out
        print(f"{title}: {what} -> {out}", flush=True)
    except SystemExit as e:
        print(f"{title}: waiting ({str(e)[:80]})", flush=True)
        return False
    return True


def run():
    os.makedirs(ROOT, exist_ok=True)
    lock = open(f"{ROOT}/lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    t, pool, results = Tools(), read(POOL, []), read(RESULTS, {})
    waiting, cleared = set(), time.time()
    while not os.path.exists(PAUSE) and os.path.ismount("/mnt/nas"):
        if time.time() - cleared > 3600:          # a run lasts days: look again at what had to wait
            waiting, cleared = set(), time.time()
        # fixes that can go now come first, then the next unchecked title
        p = next((p for p in pool if p["video"] not in waiting and step(results.get(p["video"], {}))
                  and not (step(results[p["video"]]) == "spanish" and t.quota_out())), None)
        if p:
            r = results[p["video"]]
            try:
                if not handle(t, p, r):
                    waiting.add(p["video"])
            except Exception as e:
                print(f"{p['video']}: {type(e).__name__}: {e}", flush=True)
                waiting.add(p["video"])
            save(RESULTS, results); save(POOL, pool)
            continue
        p = next((p for p in pool if p["video"] not in results and p["video"] not in waiting), None)
        if p is None:
            break
        r = results[p["video"]] = {}
        try:
            if all(os.path.exists(p[k]) for k in ("en", "es", "video")) and t.row(p["video"]):
                en, es = t.measure(p["video"], [p["en"], p["es"]])
                r.update({k: v for k, v in (("en", en), ("es", es)) if v})
        except Exception as e:                    # Bazarr or the NAS being away must not mark titles as done
            print(f"{p['video']}: not measured: {type(e).__name__}: {e}", flush=True)
            del results[p["video"]]; waiting.add(p["video"])
            time.sleep(60); continue
        save(RESULTS, results)
        print(f"[{len(results)}/{len(pool)}] {os.path.basename(p['video'])}: en {r.get('en', ['?'])[0]}, es {r.get('es', ['?'])[0]}", flush=True)


def status():
    pool, results = read(POOL, []), read(RESULTS, {})
    print(f"checked {len(results)} of {len(pool)}")
    print("still to fix:", dict(collections.Counter(step(r) for r in results.values() if step(r))))
    print("finished fixes:", dict(collections.Counter(r["done"] for r in results.values() if r.get("done"))))
    print("could not measure:", sum(1 for r in results.values() if "en" not in r or "es" not in r))


if __name__ == "__main__":
    {"build": build, "run": run, "status": status}[sys.argv[1]]()
