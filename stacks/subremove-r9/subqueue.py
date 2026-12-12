#!/usr/bin/env python3
"""Remove burned-in Russian subtitles from finished telenovela episodes (runs on r9, from cron).

Reads episodes from the torrent folders (never changes them) and writes cleaned copies to
CLEANED on the NAS, where import_cleaned.py on production hands them to Sonarr.
"""
import glob, json, os, re, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOTS = ["/mnt/media/downloads/complete", "/mnt/media/downloads/incomplete"]
CLEANED = "/mnt/media/downloads/complete/manual/cleaned"
HOME = os.path.expanduser("~/subremove-queue")
IMAGE = "eritpchy/video-subtitle-remover:1.4.0-cuda12.8"
FFMPEG = "/vsr/backend/ffmpeg/linux_x64/ffmpeg"
LAMA = "/vsr/backend/inpaint/lama_inpaint.py"
MIN_AGE = 600  # seconds a file must be unchanged before it counts as finished
# Other heavy jobs (scripts/add-stereo-audio.sh) create this file on the NAS while they run, so
# the graphics card and the disks are never busy at the same time (the UPS beeps when they are).
PAUSE_MARKER = "/mnt/media/downloads/.pause-subremove"
MARKER_MAX_AGE = 3 * 3600  # a marker older than this was left by a crashed job and is ignored


def marker_active(path=PAUSE_MARKER):
    try:
        return time.time() - os.path.getmtime(path) < MARKER_MAX_AGE
    except OSError:
        return False


def candidates(shows, roots, state):
    found = []
    for order, show in enumerate(shows):
        if not show["area"]:
            continue
        for root in roots:
            for path in glob.glob(os.path.join(root, "**", glob.escape(show["name"]) + " - S01E[0-9][0-9][0-9].avi"), recursive=True):
                key = os.path.basename(path)[:-4]
                if key in state["done"] or state["failed"].get(key, 0) >= 2:
                    continue
                if time.time() - os.path.getmtime(path) < MIN_AGE:
                    continue
                found.append((order, key, path, show))
    return [(key, path, show) for _, key, path, show in sorted(found, key=lambda f: f[:2])]


def sh(cmd, timeout=7200, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def watching_video(sessions_xml):
    """Plex lists video (movies, episodes, Live TV) as <Video> and music as <Track>. Music needs no graphics card."""
    return b"<Video " in sessions_xml


def busy():
    """True while someone is streaming or gaming, or a hand-started removal is running."""
    if marker_active() or sh(["pgrep", "-f", "^bash run.sh"]).returncode == 0:
        return True
    token = sh(["docker", "exec", "plex", "sh", "-c",
                r'sed -n "s/.*PlexOnlineToken=\"\([^\"]*\)\".*/\1/p" "/config/Library/Application Support/Plex Media Server/Preferences.xml"']).stdout.strip()
    try:
        req = urllib.request.Request("http://127.0.0.1:32400/status/sessions", headers={"X-Plex-Token": token})
        if watching_video(urllib.request.urlopen(req, timeout=10).read()):
            return True
    except OSError:
        pass  # Plex down means nobody is streaming from it
    log = os.path.expanduser("~/.config/sunshine/sunshine.log")
    if os.path.exists(log):
        with open(log, errors="replace") as f:
            events = re.findall(r"CLIENT (CONNECTED|DISCONNECTED)", f.read())
        if events and events[-1] == "CONNECTED":
            return True
    return False


def docker(args, gpu=False):
    cmd = ["docker", "run", "--rm", "--network", "none", "-v", f"{HOME}/work:/work"]
    if gpu:
        cmd += ["--name", "vsr-queue", "--gpus", "all", "--shm-size", "2g", "-v", f"{HOME}/lama_inpaint.py:{LAMA}:ro"]
    else:
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return sh(cmd + [IMAGE] + args)


def patch_lama():
    """Upstream returns no frames when its mask is empty, silently shortening the video."""
    target = f"{HOME}/lama_inpaint.py"
    if os.path.exists(target):
        return
    src = sh(["docker", "run", "--rm", "--network", "none", IMAGE, "cat", LAMA]).stdout
    old = "        return inpainted_frames"
    if src.count(old) != 1:
        sys.exit("lama_inpaint.py changed upstream; re-check the frame-drop patch")
    with open(target, "w") as f:
        f.write(src.replace(old, old + " if inpaint_area else list(input_frames)"))


def frames(name):
    out = docker([FFMPEG, "-v", "error", "-i", f"/work/{name}", "-map", "0:v", "-f", "framecrc", "-"]).stdout
    return sum(1 for line in out.splitlines() if not line.startswith("#"))


def process(key, path, show):
    work = f"{HOME}/work"
    for f in glob.glob(f"{work}/*"):
        os.remove(f)
    sh(["cp", path, f"{work}/in.avi"], check=True)
    # Steady 25 fps copy first: fed the AVI directly, picture and sound drift apart.
    docker([FFMPEG, "-v", "error", "-y", "-i", "/work/in.avi", "-r", "25", "-c:v", "libx264", "-crf", "16",
            "-c:a", "aac", "-b:a", "160k", "/work/norm.mp4"])
    ymin, ymax, xmin, xmax = map(str, show["area"])
    r = docker(["python", "backend/main.py", "-i", "/work/norm.mp4", "-o", "/work/notext.mp4",
                "--inpaint-mode", "lama", "-c", ymin, ymax, xmin, xmax], gpu=True)
    if r.returncode:
        raise RuntimeError(f"removal failed: {r.stderr[-300:]}")
    docker([FFMPEG, "-v", "error", "-y", "-i", "/work/notext.mp4", "-i", "/work/norm.mp4", "-map", "0:v:0",
            "-map", "1:a:0", "-c:v", "libx264", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy",
            "-metadata:s:a:0", "language=spa", "-movflags", "+faststart", "/work/final.mp4"])
    before, after = frames("norm.mp4"), frames("final.mp4")
    info = docker(["sh", "-c", f"{FFMPEG} -hide_banner -i /work/final.mp4 2>&1"]).stdout
    if not before or before != after:
        raise RuntimeError(f"frame count changed: {before} -> {after}")
    if "Audio:" not in info:
        raise RuntimeError("no sound in result")
    os.makedirs(CLEANED, exist_ok=True)
    sh(["cp", f"{work}/final.mp4", f"{CLEANED}/{key}.mp4.part"], check=True)
    os.rename(f"{CLEANED}/{key}.mp4.part", f"{CLEANED}/{key}.mp4")
    for f in glob.glob(f"{work}/*"):
        os.remove(f)


def main():
    os.makedirs(f"{HOME}/work", exist_ok=True)
    state_file = f"{HOME}/state.json"
    with open(f"{HERE}/shows.json") as f:
        shows = json.load(f)
    if not os.path.isdir(ROOTS[0]):
        sys.exit("NAS not mounted")
    patch_lama()
    while not busy():
        state = {"done": [], "failed": {}}
        if os.path.exists(state_file):
            with open(state_file) as f:
                state = json.load(f)
        todo = candidates(shows, ROOTS, state)
        if not todo:
            return
        key, path, show = todo[0]
        started = time.time()
        try:
            process(key, path, show)
            state["done"].append(key)
            state["failed"].pop(key, None)
            print(f"{time.ctime()} {key} done in {int(time.time() - started)}s", flush=True)
        except Exception as e:
            state["failed"][key] = state["failed"].get(key, 0) + 1
            print(f"{time.ctime()} {key} FAILED: {e}", flush=True)
        with open(state_file, "w") as f:
            json.dump(state, f)
        os.makedirs(CLEANED, exist_ok=True)
        with open(f"{CLEANED}/queue-status.json", "w") as f:
            json.dump(state, f)


if __name__ == "__main__":
    main()
