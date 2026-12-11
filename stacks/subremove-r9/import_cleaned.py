#!/usr/bin/env python3
"""Hand cleaned episodes from the r9 queue to Sonarr (runs on production, from cron)."""
import glob, json, os, re, subprocess, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CLEANED = "/mnt/media/downloads/complete/manual/cleaned"
SONARR_PATH = "/data/downloads/complete/manual/cleaned"
SEEN = os.path.expanduser("~/logs/subremove-alerted.json")
WEBHOOK_ENV = os.path.join(HERE, "../../scripts/subtitle-gate.env")


def alert(text):
    with open(WEBHOOK_ENV) as f:
        url = re.search(r"^DISCORD_WEBHOOK_URL=[\"']?([^\"'\n]+)", f.read(), re.M).group(1)
    req = urllib.request.Request(url, data=json.dumps({"content": text}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "subremove-queue"})
    urllib.request.urlopen(req, timeout=30)


def sonarr(path, key, data=None):
    req = urllib.request.Request("http://127.0.0.1:8989/api/v3/" + path,
                                 data=json.dumps(data).encode() if data else None,
                                 headers={"X-Api-Key": key, "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=300))


def sidecars(episode_id, key):
    """Subtitle files next to the current copy. Sonarr removes them when it replaces a file."""
    current = sonarr(f"episode/{episode_id}", key).get("episodeFile")
    if not current:
        return {}
    stem = os.path.splitext(current["path"].replace("/data/", "/mnt/media/", 1))[0]
    saved = {}
    for srt in glob.glob(glob.escape(stem) + ".*srt"):
        with open(srt, "rb") as f:
            saved[srt] = f.read()
    return saved


def import_one(path, show, number, key):
    episode = [e for e in sonarr(f"episode?seriesId={show['series']}", key)
               if e["seasonNumber"] == 1 and e["episodeNumber"] == number][0]
    items = sonarr("manualimport?" + urllib.parse.urlencode({"folder": SONARR_PATH, "filterExistingFiles": "false"}), key)
    item = [i for i in items if i["path"].endswith("/" + os.path.basename(path))][0]
    subtitles = sidecars(episode["id"], key)
    cmd = sonarr("command", key, {"name": "ManualImport", "importMode": "move", "files": [{
        "path": item["path"], "seriesId": show["series"], "episodeIds": [episode["id"]],
        "quality": item["quality"], "languages": [{"id": 3, "name": "Spanish"}], "releaseGroup": ""}]})
    for _ in range(60):
        status = sonarr(f"command/{cmd['id']}", key)["status"]
        if status in ("completed", "failed"):
            break
        time.sleep(5)
    if os.path.exists(path) or not sonarr(f"episode/{episode['id']}", key)["hasFile"]:
        raise RuntimeError(f"Sonarr did not take the file (command {status})")
    for srt, content in subtitles.items():
        if not os.path.exists(srt):
            with open(srt, "wb") as f:
                f.write(content)


def main():
    with open(f"{HERE}/shows.json") as f:
        shows = {s["name"]: s for s in json.load(f)}
    xml = subprocess.run(["docker", "exec", "sonarr", "cat", "/config/config.xml"],
                         capture_output=True, text=True, check=True).stdout
    key = re.search(r"<ApiKey>(.*)</ApiKey>", xml).group(1)
    seen = []
    if os.path.exists(SEEN):
        with open(SEEN) as f:
            seen = json.load(f)
    problems = {}
    for path in sorted(glob.glob(f"{CLEANED}/*.mp4")):
        m = re.fullmatch(r"(.+) - S01E(\d{3})\.mp4", os.path.basename(path))
        if not m or m.group(1) not in shows:
            continue
        try:
            import_one(path, shows[m.group(1)], int(m.group(2)), key)
            print(f"{time.ctime()} imported {os.path.basename(path)}", flush=True)
        except Exception as e:
            problems[f"import {os.path.basename(path)}"] = str(e)
    status = f"{CLEANED}/queue-status.json"
    if os.path.exists(status):
        with open(status) as f:
            for k, n in json.load(f)["failed"].items():
                if n >= 2:
                    problems[f"removal {k}"] = "failed twice, skipped (see r9 ~/subremove-queue/queue.log)"
    new = {k: v for k, v in problems.items() if k not in seen}
    if new:
        alert("Subtitle removal queue: " + "; ".join(f"{k}: {v}" for k, v in list(new.items())[:5]))
        with open(SEEN, "w") as f:
            json.dump(seen + list(new), f)


if __name__ == "__main__":
    main()
