#!/usr/bin/env python3
"""Layered router load test (mediahub-issues #102). Run on the i7.

Each step ADDS a load on top of the ones before it, while pinging the internet every
second, so the step where lag or loss gets worse is visible.

  idle      nothing added
  download  resumes the SABnzbd items whose name matches --sab-match (paused again at the end)
  upload    pushes throwaway data out at --upload-mbps (stands in for outside Plex streams)
  torrents  temporary aria2 container fetching Debian ISOs outside the VPN (many connections)
  call      no extra load: you make a call / play a game now

Usage:  python3 scripts/router-stress.py --label arris [--minutes 5] [--steps idle,download,...]
                                         [--router-ssh root@192.168.0.1]
Results: ~/router-tests/<label>-<time>/ (samples.csv, summary.txt)
"""
import argparse, csv, json, os, re, shutil, signal, statistics, subprocess, sys, tempfile, threading, time
import urllib.parse, urllib.request

ALL = "idle,download,upload,torrents,call"
BOX = "router-stress-torrents"
DEBIAN = "https://cdimage.debian.org/debian-cd/"
TITLES = ("wonderful.life,christmas.story,34th.street,white.christmas,scrooge,holiday.inn,bishops.wife,"
          "christmas.in.connecticut,shop.around.the.corner,scrooged")

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--label", required=True)
ap.add_argument("--minutes", type=float, default=5)
ap.add_argument("--steps", default=ALL)
ap.add_argument("--sab-match", default=TITLES, help="comma list of name fragments")
ap.add_argument("--upload-mbps", type=float, default=20)
ap.add_argument("--ping", default="1.1.1.1")
ap.add_argument("--router-ssh", help="OpenWrt router to read load, memory, temperature, connections from")
a = ap.parse_args()
steps = a.steps.split(",")
if set(steps) - set(ALL.split(",")):
    sys.exit("unknown step; choose from " + ALL)

out = os.path.expanduser(f"~/router-tests/{a.label}-{time.strftime('%m%d-%H%M')}")
os.makedirs(out, exist_ok=True)
stop = threading.Event()
pings, resumed, uploader, upspeed, tmp = [], [], [], [], None


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def sab(**kw):
    ini = sh(["docker", "exec", "sabnzbd", "cat", "/config/sabnzbd.ini"]).stdout
    kw.update(apikey=re.search(r"^api_key = (\S+)", ini, re.M)[1], output="json")
    ips = sh(["docker", "inspect", "sabnzbd", "-f",
              "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"]).stdout.split()
    url = f"http://{ips[0] if ips else '127.0.0.1'}:8080/api?" + urllib.parse.urlencode(kw)
    return json.load(urllib.request.urlopen(url, timeout=90))


def pinger():
    p = subprocess.Popen(["ping", "-n", "-O", "-i", "1", a.ping], stdout=subprocess.PIPE, text=True,
                         start_new_session=True)
    for line in p.stdout:
        m = re.search(r"time=([\d.]+)", line)
        if m:
            pings.append(float(m[1]))
        elif "no answer" in line or "Unreachable" in line:
            pings.append(None)
        if stop.is_set():
            break
    p.kill()


def sab_mbps():
    return round(float(sab(mode="queue")["queue"]["kbpersec"]) * 1024 * 8e-6, 1)


def router():
    if not a.router_ssh:
        return {}
    r = sh(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", a.router_ssh,
            "cut -d' ' -f1 /proc/loadavg; awk '/MemAvailable/{print $2}' /proc/meminfo; "
            "cat /proc/sys/net/netfilter/nf_conntrack_count; cat /sys/class/thermal/thermal_zone0/temp"], timeout=15)
    v = r.stdout.split()
    return dict(zip(("load", "mem_kb", "conns", "temp_mC"), v)) if len(v) == 4 else {}


def upload_loop():
    with tempfile.NamedTemporaryFile() as f:
        f.truncate(25_000_000)
        while not stop.is_set():
            p = subprocess.Popen(["curl", "-s", "-o", "/dev/null", "--limit-rate", str(int(a.upload_mbps * 125000)),
                                  "-w", "%{speed_upload}", "--data-binary", "@" + f.name,
                                  "https://speed.cloudflare.com/__up"], stdout=subprocess.PIPE, text=True)
            uploader[:] = [p]
            speed = p.communicate()[0]
            if not p.returncode:
                upspeed.append(float(speed) * 8e-6)
            elif not stop.is_set():
                print("  upload request failed, retrying")
                time.sleep(3)


def start(step):
    global tmp
    if step == "download":
        words = a.sab_match.lower().split(",")
        for s in sab(mode="queue")["queue"]["slots"]:
            name = s["filename"].lower().replace(" ", ".").replace("'", "")
            if s["status"] == "Paused" and any(w in name for w in words):
                sab(mode="queue", name="resume", value=s["nzo_id"])
                resumed.append(s["nzo_id"])
        print(f"  resumed {len(resumed)} SABnzbd items")
        if not resumed:
            raise SystemExit("nothing matched in SABnzbd; download step would test nothing")
    elif step == "upload":
        threading.Thread(target=upload_loop, daemon=True).start()
    elif step == "torrents":
        urls = []
        for folder in ("current/amd64/bt-cd/", "current/amd64/bt-dvd/", "current-live/amd64/bt-hybrid/"):
            page = urllib.request.urlopen(DEBIAN + folder, timeout=30).read().decode()
            urls += [DEBIAN + folder + n for n in re.findall(r'href="([^"]+\.torrent)"', page)]
        tmp = tempfile.mkdtemp(prefix="router-stress-")
        r = sh(["docker", "run", "-d", "--rm", "--name", BOX, "--network", "host", "-v", f"{tmp}:/d", "alpine:3",
                "sh", "-c", "apk add --no-cache aria2 >/dev/null && exec aria2c -d /d --seed-time=0 "
                "--max-overall-download-limit=5M --max-overall-upload-limit=500K --bt-max-peers=200 "
                "--max-concurrent-downloads=12 --file-allocation=none -Z " + " ".join(urls[:12])])
        if r.returncode:
            raise SystemExit("torrent container failed: " + r.stderr.strip())
        print(f"  fetching {len(urls[:12])} Debian ISOs")


def cleanup():
    stop.set()
    for p in uploader:
        p.kill()
    if tmp:
        sh(["docker", "rm", "-f", BOX])
        # files are root-owned (written inside the container), so remove them the same way
        sh(["docker", "run", "--rm", "-v", f"{tmp}:/d", "alpine:3", "sh", "-c", "rm -rf /d/* /d/.[!.]*"])
        shutil.rmtree(tmp, ignore_errors=True)
    for nzo in resumed:
        try:
            sab(mode="queue", name="pause", value=nzo)
        except Exception as e:
            print("COULD NOT PAUSE a SABnzbd item, pause it by hand:", e)


def interrupted(*_):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, interrupted)
threading.Thread(target=pinger, daemon=True).start()
rows, summary = [], ["step       ping_median  ping_95th  lost     SAB_Mbps  upload_Mbps"]
try:
    for step in steps:
        print(f"== {step} ({a.minutes:g} min)" + ("  >>> start your call or game now" if step == "call" else ""))
        start(step)
        first, begin, nrow, nup = len(pings), time.time(), len(rows), len(upspeed)
        while time.time() - begin < a.minutes * 60:
            time.sleep(10)
            row = {"time": time.strftime("%H:%M:%S"), "step": step,
                   "ping_ms": pings[-1] if pings else None,
                   "sab_mbps": sab_mbps(),
                   "upload_mbps": round(upspeed[-1], 1) if len(upspeed) > nup else None, **router()}
            rows.append(row)
            print("  " + "  ".join(f"{k}={v}" for k, v in row.items() if k not in ("step",)))
        got = pings[first:]
        ok = sorted(x for x in got if x is not None)
        mean = lambda v: statistics.mean(v) if v else 0
        summary.append(f"{step:<10} {statistics.median(ok) if ok else float('nan'):>8.1f} ms "
                       f"{ok[int(len(ok) * .95)] if ok else float('nan'):>7.1f} ms {len(got) - len(ok):>4}/{len(got):<4}"
                       f"{mean([r['sab_mbps'] for r in rows[nrow:]]):>10.1f} {mean(upspeed[nup:]):>10.1f}")
except KeyboardInterrupt:
    summary.append("(stopped early)")
finally:
    cleanup()
    if rows:
        with open(f"{out}/samples.csv", "w") as f:
            w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
            w.writeheader()
            w.writerows(rows)
    with open(f"{out}/summary.txt", "w") as f:
        f.write("\n".join(summary) + "\n")
    print("\n".join(summary), "\nsaved to", out)
