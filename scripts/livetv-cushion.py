#!/usr/bin/env python3
"""livetv-cushion.py - delay cushion between Xtreme and Plex (alleyneja/mediahub-issues#87).

Why: Xtreme delivers live TV in bursts, with routine silences of 8-14 s. Plex plays right at the
live edge with only a few seconds in hand, so one of those silences sometimes becomes a Playback
Error on a Fire TV. Threadfin's own "buffer" didn't help (Nov 26 trial): its size is just the chunk
it forwards, not a reserve, and bigger chunks made the gaps longer.

What this does: for each Plex tune, it opens the provider stream and holds CUSHION_S seconds of video
(measured on the stream's own PCR clock) before sending, then feeds Plex at exactly playback speed.
A provider silence drains the reserve instead of reaching Plex. The provider's catch-up burst after a
silence refills it. Cost: Plex sits ~CUSHION_S further behind live, and a channel change waits until the
reserve is full (shorter when the provider bursts at tune-in).

Safety:
  * every Plex connection gets its own provider connection, closed the moment Plex hangs up
    (same slot use as today)
  * no PCR found within 4 s -> plain pass-through for that stream (never holds a stream it can't time)
  * reserve never empties for good: if the provider stays silent past the cushion, data goes out as it arrives
  * turned off by clearing CUSHION_BASE in stacks/threadfin/.env, rerunning generate_live_m3u.py and
    restarting Threadfin. Plex then goes straight to the provider again.

URL: GET /x/<stream_id>.ts   (Xtreme stream id; credentials come from stacks/threadfin/.env, never the URL)
Logs (~/logs/livetv-cushion/):
  seconds.csv   ts,conn,stream_id,in_kB,out_kB,reserve_s,note       per second per connection
  sessions.csv  per connection: fill time, underruns, lowest reserve, longest provider silence, how it ended
Usage:  livetv-cushion.py            serve (systemd on production)
        livetv-cushion.py --summary
"""
import collections
import csv
import http.server
import os
import socketserver
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime

PORT = int(os.environ.get("CUSHION_PORT", "34410"))
CUSHION_S = float(os.environ.get("CUSHION_S", "15"))
FILL_MAX_S = float(os.environ.get("CUSHION_FILL_MAX_S", "25"))  # start anyway after this long, with whatever is held
PRIME_S = float(os.environ.get("CUSHION_PRIME_S", "4"))  # sent at once so Plex can probe the stream while the reserve fills
XT_HOST = os.environ.get("CUSHION_UPSTREAM", "http://link4tv.cc:80")  # override only for tests
ENV = os.path.join(os.path.dirname(os.path.realpath(__file__)), "../stacks/threadfin/.env")
DIR = os.path.expanduser("~/logs/livetv-cushion")
SECONDS_CSV = os.path.join(DIR, "seconds.csv")
SESSIONS_CSV = os.path.join(DIR, "sessions.csv")
MAX_BYTES = 200 * 1024 * 1024
_csv_lock = threading.Lock()


def load_env():
    env = {}
    with open(ENV) as f:
        for line in f:
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.strip().partition("=")
                env[k] = v
    return env


def append_csv(path, fields, rows):
    if not rows:
        return
    with _csv_lock:
        os.makedirs(DIR, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > MAX_BYTES:
            os.replace(path, path + ".1")
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(fields)
            w.writerows(rows)


class Upstream(threading.Thread):
    """Reads the provider stream into a queue of (media_pos_at_chunk_end, bytes), media on the PCR clock."""

    def __init__(self, url, ua):
        super().__init__(daemon=True)
        self.url, self.ua = url, ua
        self.q = collections.deque()
        self.cv = threading.Condition()
        self.media = 0.0          # media seconds received so far
        self.pcr_seen = False
        self.done = False
        self.stop_ev = threading.Event()
        self.in_bytes = 0
        self.last_rx = time.monotonic()
        self.longest_silence = 0.0
        self.error = ""

    def run(self):
        last_pcr, pcr_pid, rem = None, None, b""
        try:
            req = urllib.request.Request(self.url, headers={"User-Agent": self.ua})
            with urllib.request.urlopen(req, timeout=20) as r:
                while not self.stop_ev.is_set():
                    chunk = r.read1(65536)
                    if not chunk:
                        self.error = "provider closed stream"
                        break
                    now = time.monotonic()
                    self.longest_silence = max(self.longest_silence, now - self.last_rx)
                    self.last_rx = now
                    data = rem + chunk
                    i = data.find(b"\x47")
                    while 0 <= i and i + 188 <= len(data):
                        if data[i] != 0x47:
                            i = data.find(b"\x47", i + 1)
                            continue
                        if (data[i + 3] & 0x20) and data[i + 4] >= 7 and (data[i + 5] & 0x10):
                            pid = ((data[i + 1] & 0x1F) << 8) | data[i + 2]
                            if pcr_pid is None:
                                pcr_pid = pid
                            if pid == pcr_pid:
                                q = data[i + 6:i + 11]
                                pcr = ((q[0] << 25) | (q[1] << 17) | (q[2] << 9) | (q[3] << 1) | (q[4] >> 7)) / 90000.0
                                if last_pcr is not None and 0 < pcr - last_pcr < 5:
                                    self.media += pcr - last_pcr
                                last_pcr = pcr
                                self.pcr_seen = True
                        i += 188
                    rem = data[i:] if i >= 0 else b""
                    with self.cv:
                        self.q.append((self.media, chunk))
                        self.in_bytes += len(chunk)
                        self.cv.notify_all()
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"[:100]
        finally:
            with self.cv:
                self.done = True
                self.cv.notify_all()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # stream until close, no chunked encoding

    def log_message(self, *a):  # keep journald quiet; we log our own CSVs
        pass

    def do_GET(self):
        if not (self.path.startswith("/x/") and self.path.endswith(".ts") and self.path[3:-3].isdigit()):
            self.send_error(404)
            return
        sid = self.path[3:-3]
        env = load_env()
        url = f"{XT_HOST}/{env['IPTV_USERNAME']}/{env['IPTV_PASSWORD']}/{sid}.ts"
        up = Upstream(url, self.headers.get("User-Agent") or "Lavf/60.16.100")
        up.start()
        conn = uuid.uuid4().hex[:6]
        t0 = time.monotonic()
        rows, sec = [], {"in0": 0, "out": 0, "note": "connect"}
        sec_t = int(time.time())
        state = {"sent_media": 0.0, "fill_s": None, "underruns": 0, "min_reserve": None, "mode": "cushion", "end": ""}

        def tick(force=False):
            nonlocal sec_t, rows
            t = int(time.time())
            while sec_t < t or force:
                reserve = up.media - state["sent_media"]
                rows.append([datetime.fromtimestamp(sec_t).strftime("%Y-%m-%d %H:%M:%S"), conn, sid,
                             round((up.in_bytes - sec["in0"]) / 1024), round(sec["out"] / 1024), round(reserve, 1), sec["note"]])
                sec.update(in0=up.in_bytes, out=0, note="")
                sec_t += 1
                force = False
            if len(rows) >= 30:
                append_csv(SECONDS_CSV, ["ts", "conn", "stream_id", "in_kB", "out_kB", "reserve_s", "note"], rows)
                rows = []

        def send(chunk):
            self.wfile.write(chunk)
            sec["out"] += len(chunk)

        try:
            # wait for the provider to answer before committing to a 200
            with up.cv:
                up.cv.wait_for(lambda: up.q or up.done, timeout=25)
            if not up.q:
                self.send_error(502, "provider did not answer")
                state["end"] = "provider_no_answer " + up.error
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            # 1) prime: ~1 s of media at once so Plex can probe the stream
            # 2) fill: hold until CUSHION_S is in hand (or FILL_MAX_S passes)
            # 3) play: release at 1x on the media clock
            play_start_wall = None
            play_start_media = 0.0
            while True:
                with up.cv:
                    up.cv.wait(timeout=0.2)
                    if up.done and not up.q:
                        state["end"] = "provider_ended " + up.error
                        break
                tick()
                now = time.monotonic()
                if state["mode"] == "cushion" and not up.pcr_seen and now - t0 > 4:
                    state["mode"] = "passthrough"  # can't time it, so don't hold it
                    sec["note"] = "no_pcr_passthrough"
                if state["mode"] == "passthrough":
                    target = float("inf")
                elif play_start_wall is None:
                    held = up.media - state["sent_media"]
                    if held >= CUSHION_S or now - t0 >= FILL_MAX_S:
                        state["fill_s"] = round(now - t0, 1)
                        play_start_wall, play_start_media = now, state["sent_media"]
                        sec["note"] = f"playing_after_{state['fill_s']}s"
                        target = play_start_media
                    else:
                        target = PRIME_S
                else:
                    target = play_start_media + (now - play_start_wall)
                    # Anything beyond the reserve goes out at once: Plex gets the provider's tune-in
                    # burst to start up on (pacing it at 1x made start-up ~17 s slower on Nov 28),
                    # and we stay CUSHION_S behind the provider, not further.
                    if up.media - target > CUSHION_S:
                        play_start_wall -= (up.media - target) - CUSHION_S
                        target = play_start_media + (now - play_start_wall)
                # release every chunk whose media position is due
                while True:
                    with up.cv:
                        if not up.q or up.q[0][0] > target:
                            break
                        pos, chunk = up.q.popleft()
                    send(chunk)
                    state["sent_media"] = pos
                if play_start_wall is not None and state["mode"] == "cushion":
                    reserve = up.media - target
                    if state["min_reserve"] is None or reserve < state["min_reserve"]:
                        state["min_reserve"] = reserve
                    if reserve < 0:
                        # The provider went quiet longer than the cushion. Freeze the clock at the last
                        # byte we have, so that when data resumes it goes out at 1x from there and the
                        # provider's catch-up burst rebuilds the reserve, with no extra hold on top.
                        if not state.get("in_underrun"):
                            state["underruns"] += 1
                            sec["note"] = "underrun"
                        state["in_underrun"] = True
                        play_start_wall, play_start_media = now, up.media
                    else:
                        state["in_underrun"] = False
        except (BrokenPipeError, ConnectionResetError):
            state["end"] = "plex_closed"
        except Exception as e:  # noqa: BLE001
            state["end"] = f"error {type(e).__name__}: {e}"[:80]
        finally:
            up.stop_ev.set()
            try:
                tick(force=True)
            except Exception:  # noqa: BLE001
                pass
            append_csv(SECONDS_CSV, ["ts", "conn", "stream_id", "in_kB", "out_kB", "reserve_s", "note"], rows)
            append_csv(SESSIONS_CSV,
                       ["start", "seconds", "conn", "stream_id", "mode", "fill_s", "underruns", "min_reserve_s",
                        "longest_provider_silence_s", "end"],
                       [[datetime.fromtimestamp(time.time() - (time.monotonic() - t0)).strftime("%Y-%m-%d %H:%M:%S"),
                         round(time.monotonic() - t0), conn, sid, state["mode"], state["fill_s"], state["underruns"],
                         round(state["min_reserve"], 1) if state["min_reserve"] is not None else "",
                         round(up.longest_silence, 1), state["end"] or "ended"]])


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def summary():
    if not os.path.exists(SESSIONS_CSV):
        print("no sessions yet")
        return
    rows = list(csv.DictReader(open(SESSIONS_CSV)))
    longer = [r for r in rows if int(r["seconds"]) >= 60]
    print(f"{len(rows)} connections ({len(longer)} of 1 min+), "
          f"{sum(int(r['seconds']) for r in rows) / 3600:.1f} h streamed through the cushion\n")
    print(f"{'start':20}{'min':>5}{'stream':>9}{'fill s':>8}{'underruns':>10}{'low reserve':>12}{'worst silence':>14}  end")
    for r in rows[-40:]:
        print(f"{r['start']:20}{int(r['seconds']) // 60:5}{r['stream_id']:>9}{r['fill_s'] or '-':>8}{r['underruns']:>10}"
              f"{r['min_reserve_s'] or '-':>12}{r['longest_provider_silence_s']:>14}  {r['end']}")


if __name__ == "__main__":
    if "--summary" in sys.argv:
        sys.exit(summary())
    print(f"cushion {CUSHION_S}s on :{PORT}", flush=True)
    Server(("0.0.0.0", PORT), Handler).serve_forever()
