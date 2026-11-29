#!/usr/bin/env python3
"""upload-status.py - one JSON line: what production is uploading right now, and the line's last measured upload speed.

Runs on production. r9's Live TV incident notices (livetv-viewer-log.py) call it over SSH, using a key that can
run ONLY this script (forced command in ~/.ssh/authorized_keys), so a remote-viewer stall can be checked against a
full upload pipe. Reads netmon's existing logs. It measures nothing itself.

  qbit_tx_kbps / sab_tx_kbps : downloader upload, average over the last netmon 1-minute sample (minute.csv)
  minute_ts                  : when that sample was taken
  up_mbps / up_ts            : the most recent netmon upload speed test (the better of its two servers)
  up_cap_mbps / up_cap_ts    : the best upload result of the last 7 days, used as the line's capacity
"""
import json
import os
from datetime import datetime, timedelta

LOG = os.path.expanduser("~/logs/netmon")
out = {}
try:
    with open(os.path.join(LOG, "minute.csv")) as f:
        f.seek(max(0, os.path.getsize(f.name) - 4096))
        last = f.read().strip().splitlines()[-1].split(",")
    out.update(minute_ts=last[0], qbit_tx_kbps=int(float(last[2] or 0)), sab_tx_kbps=int(float(last[4] or 0)))
except Exception as e:  # noqa: BLE001
    out["minute_error"] = str(e)[:80]
try:
    path = os.path.join(LOG, "netmon.jsonl")
    with open(path) as f:
        f.seek(max(0, os.path.getsize(path) - 3_000_000))
        lines = f.read().splitlines()[1:]
    cutoff = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    best = None
    for line in reversed(lines):
        try:
            r = json.loads(line).get("row", {})
        except ValueError:
            continue
        ups = [float(r[k]) for k in ("pin_up_mbps", "alt_up_mbps") if r.get(k) not in (None, "")]
        if not ups:
            continue
        if "up_mbps" not in out:
            out.update(up_mbps=round(max(ups), 1), up_ts=r.get("ts_local", ""))
        if (r.get("ts_local") or "") < cutoff:
            break
        if best is None or max(ups) > best[0]:
            best = (max(ups), r.get("ts_local", ""))
    if best:
        # A test run while torrents upload reads low, so capacity = best result of the last week.
        out.update(up_cap_mbps=round(best[0], 1), up_cap_ts=best[1])
except Exception as e:  # noqa: BLE001
    out["speedtest_error"] = str(e)[:80]
print(json.dumps(out))
