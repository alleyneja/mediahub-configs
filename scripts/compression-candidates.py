#!/usr/bin/env python3
"""Which library files are worth re-encoding to HEVC? (mediahub-issues, Tdarr idea; read-only, run on production)

Asks Sonarr and Radarr for every file's codec and size, works out bitrate as size / runtime (Sonarr leaves the video
bitrate empty for most MKVs), and prints how much H.264 sits above each bitrate with a rough saving.
The saving factors come from the 2026-12-16 pilot (docs/tdarr-pilot.md): 24 Hours 54-58% at ~10+ Mbps,
Crime in Progress 1-11% at ~3 Mbps. They are a guess, not a measurement. Stdlib only. Changes nothing.

  compression-candidates.py            summary + top shows
  compression-candidates.py --top 40   longer show list
"""
import collections, json, re, subprocess, sys, urllib.request

H264 = ("h264", "x264", "avc")


def api_key(container):
    src = subprocess.run(["docker", "inspect", container, "--format",
                          '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Source}}{{end}}{{end}}'],
                         capture_output=True, text=True, check=True).stdout.strip()
    return re.search(r"<ApiKey>(.*)</ApiKey>", open(f"{src}/config.xml").read()).group(1)


def api(container, port, path):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v3/{path}", headers={"X-Api-Key": api_key(container)})
    return json.load(urllib.request.urlopen(req, timeout=300))


def seconds(runtime):
    try:
        p = [float(v) for v in str(runtime).split(":")]
    except ValueError:
        return 0
    while len(p) < 3:
        p.insert(0, 0)
    return p[0] * 3600 + p[1] * 60 + p[2]


def saving(mbps):
    return 0.55 if mbps >= 10 else 0.5 if mbps >= 7 else 0.4 if mbps >= 5 else 0.15 if mbps >= 3 else 0.0


def library():
    for s in api("sonarr", 8989, "series"):
        if s["statistics"]["episodeFileCount"]:
            for f in api("sonarr", 8989, f"episodefile?seriesId={s['id']}"):
                yield "tv", s["title"], f
    for m in api("radarr", 7878, "movie"):
        if m.get("movieFile"):
            yield "movie", f"{m['title']} ({m['year']})", m["movieFile"]


def main():
    top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 20
    codec_size, files = collections.Counter(), []
    total = 0
    for kind, title, f in library():
        mi = f.get("mediaInfo") or {}
        codec = (mi.get("videoCodec") or "?").lower()
        codec_size[codec] += f["size"]; total += f["size"]
        secs = seconds(mi.get("runTime", ""))
        if codec in H264 and secs >= 120:
            files.append(dict(kind=kind, title=title if kind == "tv" else "(movies)", size=f["size"], mbps=f["size"] * 8 / secs / 1e6,
                              ten_bit=mi.get("videoBitDepth") == 10))
    print(f"library {total / 1e12:.1f} TB; by codec: " + ", ".join(f"{k} {v / 1e12:.1f}" for k, v in codec_size.most_common(6)))
    for lo, hi in [(10, 1e9), (7, 10), (5, 7), (3, 5), (0, 3)]:
        s = [x for x in files if lo <= x["mbps"] < hi]
        print(f"H.264 {lo:>2}-{'+' if hi > 1e8 else hi:<3} Mbps  {len(s):5} files {sum(x['size'] for x in s) / 1e12:5.2f} TB  est. saving {sum(x['size'] * saving(x['mbps']) for x in s) / 1e12:4.2f} TB")
    big = [x for x in files if x["mbps"] >= 5]
    for kind in ("tv", "movie"):
        k = [x for x in big if x["kind"] == kind]
        print(f"{kind:5} >=5 Mbps: {len(k)} files, {sum(x['size'] for x in k) / 1e12:.2f} TB, est. saving {sum(x['size'] * saving(x['mbps']) for x in k) / 1e12:.2f} TB; 10-bit (needs care): {sum(x['ten_bit'] for x in k)}")
    groups = collections.defaultdict(lambda: [0, 0, 0.0, 0.0])
    for x in big:
        g = groups[x["title"]]; g[0] += 1; g[1] += x["size"]; g[2] += x["size"] * saving(x["mbps"]); g[3] += x["mbps"]
    print(f"\ntop {top} by estimated saving (>=5 Mbps):")
    for t, g in sorted(groups.items(), key=lambda a: -a[1][2])[:top]:
        print(f"  {t[:40]:40} {g[0]:4} files {g[1] / 1e9:6.0f} GB  avg {g[3] / g[0]:4.1f} Mbps  ~save {g[2] / 1e9:5.0f} GB")


if __name__ == "__main__":
    main()
