#!/usr/bin/env python3
"""Add a stereo AAC track to the most-watched part of the library (mediahub-issues #97). Run on production.

  audio-batch.py list    build ~/audio-batch/list.json (top 15 shows by Plex plays, then every played movie)
  audio-batch.py new     convert what Sonarr/Radarr imported since the last `new` run (hourly cron).
  audio-batch.py library queue every movie and episode behind new downloads, for `new` to work through.
  audio-batch.py run     convert them one at a time; safe to stop and start again. `touch ~/audio-batch/PAUSE` stops it.

Each file goes through add-stereo-audio.sh, which keeps a copy of the original until its checks pass; this script
then deletes that copy (Jay approved rolling deletion on 2026-12-12), and has Plex and Sonarr/Radarr re-read the file.
"""
import collections, fcntl, json, os, re, shlex, shutil, signal, subprocess, sys, time, urllib.request, xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.expanduser("~/audio-batch")
LIST, DONE, PAUSE = f"{STATE}/list.json", f"{STATE}/done.tsv", f"{STATE}/PAUSE"
BACKUPS = "/mnt/media/downloads/audio-pilot/originals"
R9 = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "HostKeyAlias=192.168.0.149", "jay@192.168.0.22"]
MIN_FREE = 500e9
REFRESH = 3600          # a long `new` run asks Sonarr/Radarr for fresh imports this often
TIMEOUT = 3 * 3600      # one conversion; anything longer is hung
WEBHOOK_ENV = os.path.join(HERE, "lidarr-ytdl-audit.env")   # gitignored, #media-alerts
FIRST_SINCE = "2026-12-12T00:00:00Z"   # the batch list was built this day

# Runs on r9: the Plex token stays there.
PLEX = r'''
import json,re,subprocess,sys,urllib.parse,urllib.request
p=subprocess.run(["docker","exec","plex","cat","/config/Library/Application Support/Plex Media Server/Preferences.xml"],capture_output=True,text=True,check=True).stdout
T=re.search(r'PlexOnlineToken="([^"]+)"',p).group(1)
def call(path,method="GET"):
    return urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:32400"+path,method=method,headers={"X-Plex-Token":T}),timeout=300).read()
'''


def plex(body, *args):
    p = subprocess.run(R9 + ["python3", "-"] + [shlex.quote(x) for x in args], input=PLEX + body, capture_output=True, text=True, timeout=900)
    if p.returncode:
        raise OSError(p.stderr.strip()[-200:])
    return p.stdout


# Sonarr/Radarr language names -> the codes ffprobe reports
LANGUAGES = {name: set(codes.split()) for name, codes in {
    "English": "eng en", "Japanese": "jpn ja", "Spanish": "spa es", "Chinese": "chi zho yue cmn zh", "Korean": "kor ko",
    "French": "fre fra fr", "German": "ger deu de", "Polish": "pol pl", "Portuguese": "por pt", "Hungarian": "hun hu",
    "Italian": "ita it", "Danish": "dan da"}.items()}


def lang(stream):
    return (stream.get("tags") or {}).get("language") or "und"


def source_track(streams, original=None):
    """Index (among the audio tracks) of the track the stereo one is built from. The default one (else the first) when it
    is English, untagged or the title's original language. A release that flags some other dub as default gives way to
    the original language, else English. Every original track stays in the file."""
    default = next((i for i, s in enumerate(streams) if (s.get("disposition") or {}).get("default")), 0)
    own, english = LANGUAGES.get(original), LANGUAGES["English"]
    if not streams or not own or lang(streams[default]) in own | english | {"und"}:
        return default
    for codes in (own, english):
        for i, s in enumerate(streams):
            title = ((s.get("tags") or {}).get("title") or "").lower()
            if lang(s) in codes and "commentary" not in title and "description" not in title:
                return i
    return default


def skip_reason(streams, original=None):
    """None = convert. A file that already starts with stereo AAC is redone only if that track is in the wrong language."""
    if not streams:
        return "no audio track"
    first = streams[0]
    if first.get("codec_name") == "aac" and first.get("channels") == 2 \
            and lang(first) == lang(streams[source_track(streams, original)]):
        return "already stereo AAC first"
    return None


def arr_key(name):
    d = subprocess.run(["docker", "inspect", name, "--format", '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Source}}{{end}}{{end}}'],
                       capture_output=True, text=True, check=True).stdout.strip()
    return re.search(r"<ApiKey>(.*)</ApiKey>", open(f"{d}/config.xml").read()).group(1)


def arr(name, path, body=None):
    port = {"sonarr": 8989, "radarr": 7878}[name]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v3/{path}", data=json.dumps(body).encode() if body else None,
                                 headers={"X-Api-Key": arr_key(name), "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=300))


def build_list():
    norm = lambda s: re.sub(r"[^a-z0-9]", "", re.sub(r"\(\d{4}\)", "", s.lower()))
    hist = ET.fromstring(plex('sys.stdout.write(call("/status/sessions/history/all?X-Plex-Container-Start=0&X-Plex-Container-Size=20000").decode())'))
    shows, movies = collections.Counter(), collections.Counter()
    for v in hist:
        if int(v.get("viewedAt", 0)) < time.time() - 365 * 86400:
            continue
        if v.get("type") == "episode" and v.get("grandparentTitle"):
            shows[norm(v.get("grandparentTitle"))] += 1
        elif v.get("type") == "movie" and v.get("title"):
            movies[(norm(v.get("title")), (v.get("originallyAvailableAt") or "")[:4])] += 1
    local = lambda p: p.replace("/data/", "/mnt/media/", 1)
    series = {norm(s["title"]): s for s in arr("sonarr", "series")}
    items = []
    for name, _ in [x for x in shows.most_common() if x[0] in series][:15]:
        s = series[name]
        for f in sorted(arr("sonarr", f"episodefile?seriesId={s['id']}"), key=lambda f: f["path"]):
            items.append({"app": "sonarr", "id": s["id"], "path": local(f["path"])})
    library = collections.defaultdict(list)
    for m in arr("radarr", "movie"):
        library[norm(m["title"])].append(m)
    for (name, year), _ in movies.most_common():
        for m in [m for m in library.get(name, []) if not year or abs(m.get("year", 0) - int(year)) <= 1][:1]:
            if m.get("movieFile"):
                items.append({"app": "radarr", "id": m["id"], "path": local(m["movieFile"]["path"])})
    os.makedirs(STATE, exist_ok=True)
    json.dump(items, open(LIST, "w"), indent=1)
    print(f"{len(items)} files listed, {sum(os.path.getsize(i['path']) for i in items if os.path.exists(i['path'])) / 1e12:.2f} TB")
    print("by type:", dict(collections.Counter(os.path.splitext(i["path"])[1] for i in items)))


def playing():
    return set(plex('print(chr(10).join(p.get("file") or "" for p in __import__("xml.etree.ElementTree").etree.ElementTree.fromstring(call("/status/sessions")).iter("Part")))').splitlines())


def plex_reread(path):
    """Partial scan of the folder, then analyze the item, so Plex does not keep the old stream list."""
    plex(r'''
import time,xml.etree.ElementTree as ET
f=sys.argv[1]; sec,typ=("2",4) if f.startswith("/data/media/tv/") else ("1",1)
call("/library/sections/%s/refresh?path=%s"%(sec,urllib.parse.quote(f.rsplit("/",1)[0])))
time.sleep(20)
for v in ET.fromstring(call("/library/sections/%s/all?type=%d&file=%s"%(sec,typ,urllib.parse.quote(f)))).iter("Video"):
    call("/library/metadata/%s/analyze"%v.get("ratingKey"),"PUT")
''', path.replace("/mnt/media/", "/data/media/", 1))


def note(path, outcome):
    with open(DONE, "a") as fh:
        fh.write(f"{time.strftime('%F %T')}\t{outcome}\t{path}\n")
    print(f"{outcome}: {path}", flush=True)


def convert_file(path, track):
    """Run add-stereo-audio.sh on one file. False when it hung and was killed, together with its ffmpeg."""
    p = subprocess.Popen([os.path.join(HERE, "add-stereo-audio.sh"), path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "SRC_TRACK": str(track)})
    try:
        p.wait(timeout=TIMEOUT)
        return True
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        if os.path.exists(path + ".new"):
            os.remove(path + ".new")
        return False


def convert_one(item):
    """Convert one file and tell Plex and the *arr. Returns "OK", "SKIP why" or "FAIL why"."""
    path = item["path"]
    if not os.path.exists(path):
        return "SKIP gone"
    if not path.endswith((".mkv", ".mp4", ".m4v")):
        return "SKIP not an mkv or mp4"
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=codec_name,channels:stream_tags=language,title:stream_disposition=default", "-of", "json", path],
                           capture_output=True, text=True, timeout=600)
    if probe.returncode:
        return "FAIL cannot read"
    streams = json.loads(probe.stdout).get("streams", [])
    title = arr(item["app"], f"{'movie' if item['app'] == 'radarr' else 'series'}/{item['id']}")
    original = (title.get("originalLanguage") or {}).get("name")
    why = skip_reason(streams, original)
    if why:
        return f"SKIP {why}"
    if not convert_file(path, source_track(streams, original)):
        return f"FAIL still running after {TIMEOUT // 3600} h; killed"
    backup = os.path.join(BACKUPS, os.path.relpath(path, "/mnt/media"))
    now = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name,channels", "-of", "csv=p=0", path],
                         capture_output=True, text=True, timeout=600).stdout.strip().rstrip(",")
    if now != "aac,2" or not os.path.exists(backup):
        return "FAIL see ~/logs/add-stereo-audio.log"
    os.remove(backup)                      # the new file passed the stream-count and length checks before it replaced this
    try:
        plex_reread(path)
        arr(item["app"], "command", {"name": "RescanMovie", "movieId": item["id"]} if item["app"] == "radarr"
            else {"name": "RescanSeries", "seriesId": item["id"]})
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"converted, but Plex/{item['app']} could not be told: {e}", flush=True)
    return "OK"


def only_one_at_a_time():
    """Holds a lock for the life of the returned file; the batch and the new-downloads job never convert together."""
    os.makedirs(STATE, exist_ok=True)
    fh = open(f"{STATE}/new.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
    return fh


def add_imports(pending, app, records):
    """Add Sonarr/Radarr import history records to the pending files, keyed by path on this host."""
    for r in records:
        path = (r.get("data") or {}).get("importedPath")
        if path:
            pending[path.replace("/data/", "/mnt/media/", 1)] = {"app": app, "id": r["seriesId" if app == "sonarr" else "movieId"], "tries": 0}
    return pending


def settle(pending, path, outcome):
    """Drop a finished file. A failed one is tried once more; True means it failed twice and should be reported."""
    if outcome.startswith("FAIL"):
        pending[path]["tries"] += 1
        if pending[path]["tries"] < 2:
            return False
        del pending[path]
        return True
    del pending[path]
    return False


def save(path, data):
    with open(path + ".tmp", "w") as fh:
        json.dump(data, fh, indent=1)
    os.replace(path + ".tmp", path)


def add_library(pending):
    """Queue every movie, then every episode. Backlog entries wait for anything newly downloaded."""
    local = lambda p: p.replace("/data/", "/mnt/media/", 1)
    for m in arr("radarr", "movie"):
        if m.get("movieFile"):
            pending.setdefault(local(m["movieFile"]["path"]), {"app": "radarr", "id": m["id"], "tries": 0})
    for s in arr("sonarr", "series"):
        for f in arr("sonarr", f"episodefile?seriesId={s['id']}"):
            pending.setdefault(local(f["path"]), {"app": "sonarr", "id": s["id"], "tries": 0})
    for entry in pending.values():
        entry["backlog"] = True
    return pending


def library():
    lock = only_one_at_a_time()
    state_file = f"{STATE}/new.json"
    state = json.load(open(state_file)) if os.path.exists(state_file) else {"since": FIRST_SINCE, "pending": {}}
    add_library(state["pending"])
    save(state_file, state)
    print(f"{len(state['pending'])} files pending", flush=True)


def failure_message(paths):
    lines = [f"**Stereo audio:** {len(paths)} file(s) failed twice; the originals are unchanged. Log: ~/logs/add-stereo-audio.log"]
    for p in paths:
        line = f"- {os.path.basename(p)}"
        if len("\n".join(lines + [line])) > 1800:
            lines.append("- ..."); break
        lines.append(line)
    return "\n".join(lines)


def post(msg):
    try:
        url = next(l.split("=", 1)[1].strip() for l in open(WEBHOOK_ENV) if l.startswith("DISCORD_WEBHOOK_URL="))
        urllib.request.urlopen(urllib.request.Request(url, data=json.dumps({"content": msg}).encode(),
                               headers={"Content-Type": "application/json", "User-Agent": "mediahub"}), timeout=30)
    except (OSError, StopIteration) as e:
        print(f"not posted to Discord ({e}):\n{msg}", flush=True)


def new():
    """`new [--limit N]`"""
    run_new(int(sys.argv[3]) if sys.argv[2:3] == ["--limit"] else None)


def fetch_imports(state, state_file):
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    # both must answer before the cursor moves, or an import could be missed for good
    found = {app: arr(app, f"history/since?date={state['since']}&eventType=downloadFolderImported") for app in ("sonarr", "radarr")}
    for app, records in found.items():
        add_imports(state["pending"], app, records)
    state["since"] = now
    save(state_file, state)
    print(f"{len(state['pending'])} files pending", flush=True)


def next_file(pending, tried):
    """A new download before anything from the backlog."""
    left = [p for p in pending if p not in tried]
    return next((p for p in left if not pending[p].get("backlog")), left[0] if left else None)


def run_new(limit=None):
    """Convert what Sonarr and Radarr imported since the last run. Returns the files that failed twice."""
    lock = only_one_at_a_time()
    if os.path.exists(PAUSE):
        print("PAUSE file present; stopping", flush=True); return []
    if not os.path.ismount("/mnt/nas"):
        sys.exit("NAS not mounted; stopping")
    if shutil.disk_usage("/mnt/media").free < MIN_FREE:
        print("less than 500 GB free; stopping", flush=True); return []
    state_file = f"{STATE}/new.json"
    state = json.load(open(state_file)) if os.path.exists(state_file) else {"since": FIRST_SINCE, "pending": {}}
    pending = state["pending"]
    fetch_imports(state, state_file)
    fetched, tried, failed, unreported, done = time.time(), set(), [], [], 0

    def report():
        if unreported:
            post(failure_message(unreported))
            unreported.clear()
    try:
        while not os.path.exists(PAUSE) and (limit is None or done < limit):
            if time.time() - fetched >= REFRESH:
                report()
                try:
                    fetch_imports(state, state_file)
                    tried.clear()
                except (OSError, ValueError) as e:
                    print(f"cannot ask for new imports ({e}); carrying on", flush=True)
                fetched = time.time()
            if not os.path.ismount("/mnt/nas"):   # a run lasts weeks; without the NAS every file looks deleted
                sys.exit("NAS not mounted; stopping")
            if shutil.disk_usage("/mnt/media").free < MIN_FREE:
                print("less than 500 GB free; stopping", flush=True); break
            path = next_file(pending, tried)
            if path is None:
                break
            tried.add(path)
            if not os.path.exists(path):           # deleted, or replaced under a new name that history will bring
                del pending[path]; save(state_file, state); continue
            try:
                busy = playing()
            except (OSError, subprocess.TimeoutExpired) as e:
                print(f"cannot ask Plex what is playing ({e}); trying again next run", flush=True); break
            if path.replace("/mnt/media/", "/data/media/", 1) in busy:
                continue
            if os.stat(path).st_nlink > 1:
                print(f"also seeding, will take its space twice: {path}", flush=True)
            try:
                outcome = convert_one({**pending[path], "path": path})
            except (OSError, subprocess.TimeoutExpired, ValueError) as e:
                outcome = f"FAIL {e}"
            note(path, outcome)
            done += outcome == "OK" or outcome.startswith("FAIL")
            if settle(pending, path, outcome):
                failed.append(path); unreported.append(path)
            save(state_file, state)
    finally:
        report()
    return failed


def run():
    lock = only_one_at_a_time()
    items = json.load(open(LIST))
    # SKIP lines for reasons that no longer skip (first run: not an mkv, foreign first track, default not first) are looked at again
    retry = ("SKIP not an mkv", "SKIP first track is", "SKIP the default track is not")
    finished = {p[2] for p in (l.rstrip("\n").split("\t") for l in open(DONE)) if not p[1].startswith(retry)} if os.path.exists(DONE) else set()
    only = set(sys.argv[2:])                   # `run PATH...` = a trial on just these files
    todo = [i for i in items if i["path"] not in finished and (not only or i["path"] in only)]
    print(f"{len(todo)} of {len(items)} files to look at", flush=True)
    while todo:
        if os.path.exists(PAUSE):
            return print("PAUSE file present; stopping", flush=True)
        if not os.path.ismount("/mnt/nas"):   # without the NAS every file looks "gone" and would be skipped for good
            sys.exit("NAS not mounted; stopping (the service retries)")
        if shutil.disk_usage("/mnt/media").free < MIN_FREE:
            return print("less than 500 GB free; stopping", flush=True)
        try:
            busy = playing()
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"cannot ask Plex what is playing ({e}); waiting", flush=True); time.sleep(300); continue
        item = next((i for i in todo if i["path"].replace("/mnt/media/", "/data/media/", 1) not in busy), None)
        if item is None:
            time.sleep(300); continue
        todo.remove(item)
        note(item["path"], convert_one(item))
    print("batch finished", flush=True)


if __name__ == "__main__":
    {"list": build_list, "run": run, "new": new, "library": library}[sys.argv[1]]()
