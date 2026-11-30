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
# 20, not 15 (Nov 29): on lumpy channels (Fox News) the reserve sawtooths and averaged ~10 s against a 15 s target,
# dipping to 0.9 s under an 11 s provider silence. A 20 s target keeps the typical reserve near 15 s.
CUSHION_S = float(os.environ.get("CUSHION_S", "20"))
# 4, not 25 (Nov 29): a Fire TV plays the PRIME_S of video, shows "buffering", and stops with Playback Error about
# 4 s later. Holding the stream until CUSHION_S was in hand (13-25 s at a 20 s target) killed every tune whose
# fill ran long: Plex log 15:30:59 first segments, 15:31:03 buffering, 15:31:07 client stopped. So play starts
# 4 s after connect, and the reserve is what Xtreme's tune-in burst already delivered (typically 10-20 s).
FILL_MAX_S = float(os.environ.get("CUSHION_FILL_MAX_S", "4"))
RATE_WIN_S = 120.0     # input byte rate is averaged over this long
CORRECT_S = 60.0      # a reserve that is off by N s is corrected over roughly this many seconds
PRIME_S = float(os.environ.get("CUSHION_PRIME_S", "4"))  # sent at once so Plex can probe the stream while the reserve fills
# Xtreme sometimes goes silent for 20 s+ (Nov 29: three Playback Errors on one channel, 19:17/19:56/20:27, each
# exactly when the read timed out and the cushion ended the stream). Now a silence this long, or the provider
# closing the stream, opens a new provider connection behind the same Plex connection; the reserve covers the
# gap and the new connection's tune-in burst refills it. Normal silences are 8-14 s and recover on their own.
RECONNECT_S = float(os.environ.get("CUSHION_RECONNECT_S", "15"))
GIVE_UP_S = float(os.environ.get("CUSHION_GIVE_UP_S", "90"))  # no video for this long -> end the stream as before
TEST_DROP_S = float(os.environ.get("CUSHION_TEST_DROP_S", "0"))  # tests only: drop the provider after N s
XT_HOST = os.environ.get("CUSHION_UPSTREAM", "http://link4tv.cc:80")  # override only for tests
ENV = os.path.join(os.path.dirname(os.path.realpath(__file__)), "../stacks/threadfin/.env")
DIR = os.path.expanduser("~/logs/livetv-cushion")
SECONDS_CSV = os.path.join(DIR, "seconds.csv")
# in_media_s / out_media_s: video seconds received / sent this second by the stream's PCR clock. With in_kB they
# tell a provider slowdown (both fall) from a low-bitrate stretch of the channel (kB fall, media keeps pace).
SECONDS_FIELDS = ["ts", "conn", "stream_id", "in_kB", "out_kB", "reserve_s", "note", "in_media_s", "out_media_s"]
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
        self.reconnects = 0
        self.note = ""            # picked up by the per-second log

    def run(self):
        try:
            while not self.stop_ev.is_set():
                got = self._read_once()
                if self.stop_ev.is_set():
                    break
                if not got and self.reconnects == 0 and self.in_bytes == 0:
                    break                     # never answered: the handler reports provider_no_answer
                if time.monotonic() - self.last_rx > GIVE_UP_S:
                    self.error += f" (gave up after {self.reconnects} reconnects)"
                    break
                if not got:
                    self.stop_ev.wait(3)      # failed reconnect (e.g. slot still counted busy): pause, retry
                    if self.stop_ev.is_set():
                        break
                self.reconnects += 1
                self.note = f"reconnect_{self.reconnects} ({self.error})"[:80]
        finally:
            with self.cv:
                self.done = True
                self.cv.notify_all()

    def _read_once(self):
        """One provider connection. Returns True if it delivered any data. PCR state restarts with it, so the
        new connection's clock jump is never counted as media."""
        last_pcr, pcr_pid, rem, got, t_open = None, None, b"", False, time.monotonic()
        try:
            req = urllib.request.Request(self.url, headers={"User-Agent": self.ua})
            with urllib.request.urlopen(req, timeout=RECONNECT_S) as r:
                while not self.stop_ev.is_set():
                    if TEST_DROP_S and self.reconnects == 0 and time.monotonic() - t_open > TEST_DROP_S:
                        self.error = "test drop"
                        break
                    chunk = r.read1(65536)
                    if not chunk:
                        self.error = "provider closed stream"
                        break
                    got = True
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
        return got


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
        rows, sec = [], {"in0": 0, "out": 0, "m0": 0.0, "sm0": 0.0, "note": "connect"}
        sec_t = int(time.time())
        state = {"sent_media": 0.0, "sent_bytes": 0, "reserve_s": 0.0, "fill_s": None, "underruns": 0,
                 "min_reserve": None, "mode": "cushion", "end": "", "in_underrun": False}

        def tick(force=False):
            nonlocal sec_t, rows
            t = int(time.time())
            while sec_t < t or force:
                rows.append([datetime.fromtimestamp(sec_t).strftime("%Y-%m-%d %H:%M:%S"), conn, sid,
                             round((up.in_bytes - sec["in0"]) / 1024), round(sec["out"] / 1024),
                             round(state["reserve_s"], 1), sec["note"],
                             round(up.media - sec["m0"], 2), round(state["sent_media"] - sec["sm0"], 2)])
                sec.update(in0=up.in_bytes, out=0, m0=up.media, sm0=state["sent_media"], note="")
                sec_t += 1
                force = False
            if len(rows) >= 30:
                append_csv(SECONDS_CSV, SECONDS_FIELDS, rows)
                rows = []

        def send(chunk, pos):
            self.wfile.write(chunk)
            sec["out"] += len(chunk)
            state["sent_bytes"] += len(chunk)
            state["sent_media"] = pos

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

            # 1) prime: PRIME_S of video at once so Plex can start up on it
            # 2) fill: hold until CUSHION_S is in hand (by the stream's PCR clock) or FILL_MAX_S passes
            # 3) play: paced by BYTES, not by PCR. The PCR clock miscounts on some channels (Nov 28:
            #    FS1 read 1.8x real time, and ESPN drained a 15 s reserve to 6 s in 4 min), so after
            #    the fill the release rate is the measured input byte rate, nudged to hold the reserve
            #    at CUSHION_S. A provider silence drains the reserve at the stream's normal rate.
            playing = False
            rate0 = None          # bytes per media second at fill time (initial rate estimate)
            hist = collections.deque()  # (t, total input bytes) for the rolling input rate
            budget = 0.0
            last = time.monotonic()
            while True:
                with up.cv:
                    up.cv.wait(timeout=0.2)
                    if up.done and not up.q:
                        state["end"] = "provider_ended " + up.error
                        break
                if up.note:
                    sec["note"], up.note = up.note, ""
                tick()
                now = time.monotonic()
                dt, last = min(now - last, 1.0), now
                if state["mode"] == "cushion" and not up.pcr_seen and now - t0 > 4:
                    state["mode"] = "passthrough"  # can't time the fill, so don't hold it
                    sec["note"] = "no_pcr_passthrough"
                if state["mode"] == "passthrough":
                    while True:
                        with up.cv:
                            if not up.q:
                                break
                            pos, chunk = up.q.popleft()
                        send(chunk, pos)
                    continue
                if not playing:
                    held_media = up.media - state["sent_media"]
                    state["reserve_s"] = held_media
                    if held_media >= CUSHION_S or now - t0 >= FILL_MAX_S:
                        playing = True
                        state["fill_s"] = round(now - t0, 1)
                        sec["note"] = f"playing_after_{state['fill_s']}s"
                        rate0 = up.in_bytes / max(up.media, 1.0)
                        play_t = now
                        held = up.in_bytes - state["sent_bytes"]
                        budget = max(0.0, held - CUSHION_S * rate0)  # surplus beyond the reserve goes now
                    else:
                        while True:  # prime
                            with up.cv:
                                if not up.q or up.q[0][0] > PRIME_S:
                                    break
                                pos, chunk = up.q.popleft()
                            send(chunk, pos)
                        continue
                hist.append((now, up.in_bytes))
                while hist and now - hist[0][0] > RATE_WIN_S:
                    hist.popleft()
                if now - play_t >= 30 and hist[-1][0] - hist[0][0] >= 20:
                    rate = (hist[-1][1] - hist[0][1]) / (hist[-1][0] - hist[0][0])
                else:
                    rate = rate0
                rate = max(rate, 50_000.0)
                held = up.in_bytes - state["sent_bytes"]
                reserve = held / rate
                state["reserve_s"] = reserve
                factor = min(1.25, max(1.0, 1 + (reserve - CUSHION_S) / CORRECT_S))  # never slower than real time: the player has only a few seconds in hand at start
                budget += rate * factor * dt
                if reserve > CUSHION_S + 3:       # e.g. a catch-up burst bigger than the reserve needs
                    budget += held - CUSHION_S * rate
                sent_any = False
                while True:
                    with up.cv:
                        if not up.q or budget < len(up.q[0][1]):
                            empty = not up.q
                            break
                        pos, chunk = up.q.popleft()
                    budget -= len(chunk)
                    send(chunk, pos)
                    sent_any = True
                if empty:
                    budget = min(budget, 0.0)     # no saved-up credit while starved: the catch-up burst refills the reserve
                    if not state["in_underrun"] and not sent_any:
                        state["underruns"] += 1
                        sec["note"] = "underrun"
                        state["in_underrun"] = True
                elif sent_any:
                    state["in_underrun"] = False
                if state["min_reserve"] is None or reserve < state["min_reserve"]:
                    state["min_reserve"] = reserve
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
            append_csv(SECONDS_CSV, SECONDS_FIELDS, rows)
            append_csv(SESSIONS_CSV,
                       ["start", "seconds", "conn", "stream_id", "mode", "fill_s", "underruns", "min_reserve_s",
                        "longest_provider_silence_s", "end"],
                       [[datetime.fromtimestamp(time.time() - (time.monotonic() - t0)).strftime("%Y-%m-%d %H:%M:%S"),
                         round(time.monotonic() - t0), conn, sid, state["mode"], state["fill_s"], state["underruns"],
                         round(state["min_reserve"], 1) if state["min_reserve"] is not None else "",
                         round(up.longest_silence, 1),
                         (state["end"] or "ended") + (f" ({up.reconnects} reconnects)" if up.reconnects else "")]])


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
