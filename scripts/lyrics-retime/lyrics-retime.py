#!/usr/bin/env python3
"""Re-time .lrc lyric sidecars against the song's actual vocals (mediahub-issues #91).

The .lrc files come from LRCLIB (scripts/lrclib-embed-lyrics.py). Volunteers timed each entry
against their own copy of the song, so ours usually run early, mostly by 0.1-0.3s and sometimes
by ~1s. This script finds where each line is really sung and moves the timestamps there.

Per song:
  1. Demucs (htdemucs) splits out the vocals.
  2. WhisperX forced alignment (wav2vec2 large, facebook/wav2vec2-large-960h-lv60-self) places the
     lyric text on the vocals in one pass over the whole song. No transcription: the lyrics ARE
     the transcript.
  3. Safety rule: shift = median(aligned - original). The song is only changed when at least
     AGREE of its lines sit within BAND of that shift and |shift| <= MAX_SHIFT. Lines near the shift
     take their aligned time; outliers are moved by the shift. Otherwise the file is left alone
     ("kept"): a different recording, a live version, or alignment that lost its place.
  4. Every changed line is shown LEAD seconds early, so the highlight lands as the word starts.
     Jay tuned this by ear (Dec 2 2026): 0.0 sounded late, 0.2 "almost dead on".
Only timestamps change: text, blank break lines and line order are kept byte-for-byte.

Bookkeeping (in --home, default ~/lyrics-retime):
  state.db  (sha1, path) of every .lrc judged, so each file is handled once; a changed .lrc is
            re-judged. Content we wrote is recognised at ANY path, so Lidarr renames/moves don't
            cause a redo. Keyed on path too because the same song on an album and a compilation
            often has identical lyrics but different audio. Also caches stat() per path so the
            nightly scan doesn't re-read ~22k files over NFS.
  backup/   the original of every file we change, the first time only (never overwritten),
            mirrored under the library root. To undo one file, copy it back.
Dry run unless --apply. Pauses while a Moonlight/Sunshine game stream is active (GPU is shared).
"""
import argparse
import concurrent.futures
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ALIGN_MODEL = "facebook/wav2vec2-large-960h-lv60-self"
DEMUCS_MODEL = "htdemucs"
LEAD, AGREE, BAND, MAX_SHIFT = 0.2, 0.6, 0.5, 3.0
MIN_LINES = 4  # fewer timed lines than this: too little to judge, keep
MAX_SECONDS = 360  # longer tracks are kept: whole-song alignment memory grows with length (7 min peaked at 13.4 of 16 GB alone)
AUDIO_EXTS = (".flac", ".mp3", ".m4a", ".opus", ".ogg", ".wav")
TAG = re.compile(r"^\[(\d+):(\d+(?:\.\d+)?)\](.*)$")
MULTI_TAG = re.compile(r"^\[\d+:\d+(?:\.\d+)?\]\s*\[\d+:\d+(?:\.\d+)?\]")
SUNSHINE_LOG = os.path.expanduser("~/.config/sunshine/sunshine.log")
PLEX_PREFS = "/srv/docker/plex/Library/Application Support/Plex Media Server/Preferences.xml"
SR_ALIGN = 16000

# ffmpeg from imageio-ffmpeg is linked into the venv's bin/, so keep that dir on PATH
# VRAM cap (GiB). r9's 16 GB is shared with SubGen (Bazarr requests, ~5 GB), ebook2audiobook (~3 GB)
# and Plex/Sunshine NVENC. Uncapped, this job peaked at 10 GB during the Dec 2026 bulk run and
# SubGen and e2a died with CUDA OOM. A song that needs more than the cap raises OOM, is logged as
# ERROR, keeps its original lyrics, and is retried later (error_ok_to_retry). Set before torch loads.
VRAM_CAP_GIB = float(os.environ.get("RETIME_VRAM_GIB", "9"))
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")


def log(msg):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def sha1(b):
    return hashlib.sha1(b).hexdigest()


def fmt(t):
    t = max(0.0, t)
    return f"[{int(t // 60):02d}:{t % 60:05.2f}]"


# ---------- state ----------

def open_state(path):
    db = sqlite3.connect(path)
    # (content, path) pairs already judged. Keyed on BOTH: the same song on an album and a
    # compilation often has byte-identical lyrics but different audio, so content alone isn't enough.
    cols = [r[1] for r in db.execute("PRAGMA table_info(judged)")]
    pk = [r[1] for r in db.execute("PRAGMA table_info(judged)") if r[5]]
    if cols and pk == ["hash"]:  # migrate the first schema (hash-only key)
        db.execute("ALTER TABLE judged RENAME TO judged_v1")
    db.execute("""CREATE TABLE IF NOT EXISTS judged (
        hash TEXT, path TEXT, verdict TEXT, shift REAL, agree REAL, at TEXT, PRIMARY KEY (hash, path))""")
    if cols and pk == ["hash"]:
        db.execute("INSERT OR IGNORE INTO judged SELECT hash, path, verdict, shift, agree, at FROM judged_v1")
        db.execute("DROP TABLE judged_v1")
        db.commit()
    db.execute("""CREATE TABLE IF NOT EXISTS errors (
        path TEXT PRIMARY KEY, hash TEXT, tries INTEGER, last TEXT, msg TEXT)""")
    # scan cache: reading + hashing ~22k sidecars over mergerfs/NFS takes ~8 min, stat() is cheap
    db.execute("""CREATE TABLE IF NOT EXISTS seen (
        path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, hash TEXT)""")
    return db


def remember(db, path, h):
    try:
        st = os.stat(path)
    except OSError:
        return
    db.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?)", (path, st.st_mtime_ns, st.st_size, h))


def mark(db, h, path, verdict, shift=None, agree=None):
    db.execute("INSERT OR REPLACE INTO judged VALUES (?,?,?,?,?,?)",
               (h, path, verdict, shift, agree, dt.datetime.now().isoformat(timespec="seconds")))


def error_ok_to_retry(db, path, h):
    r = db.execute("SELECT hash, tries, last FROM errors WHERE path=?", (path,)).fetchone()
    if not r or r[0] != h:
        return True
    tries, last = r[1], dt.datetime.fromisoformat(r[2])
    return tries < 3 and dt.datetime.now() - last > dt.timedelta(days=7)


def note_error(db, path, h, msg):
    r = db.execute("SELECT hash, tries FROM errors WHERE path=?", (path,)).fetchone()
    tries = (r[1] + 1) if r and r[0] == h else 1
    db.execute("INSERT OR REPLACE INTO errors VALUES (?,?,?,?,?)",
               (path, h, tries, dt.datetime.now().isoformat(timespec="seconds"), msg[:300]))


# ---------- GPU sharing ----------

def stream_active():
    """True while a Sunshine client is connected or the GPU video encoder is in use."""
    try:
        with open(SUNSHINE_LOG, errors="replace") as f:
            last = [l for l in f if "CLIENT CONNECTED" in l or "CLIENT DISCONNECTED" in l]
        if last and "CLIENT CONNECTED" in last[-1]:
            return True
    except OSError:
        pass
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=encoder.stats.sessionCount",
                              "--format=csv,noheader"], capture_output=True, text=True, timeout=20)
        return any(int(x) > 0 for x in out.stdout.split() if x.strip().isdigit())
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def wait_for_gpu(enabled):
    if not enabled:
        return
    if stream_active():
        log("PAUSE game stream / GPU encoder in use; waiting")
        while stream_active():
            time.sleep(60)
        log("RESUME")


# ---------- audio + models ----------

def decode(path, sr):
    """Stereo float32 [2, n] at sr via ffmpeg."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
                          "-ac", "2", "-ar", str(sr), "-f", "f32le", "-"],
                         capture_output=True, timeout=300)
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError("ffmpeg: " + out.stderr.decode(errors="replace").strip()[-200:])
    import numpy as np
    return np.frombuffer(out.stdout, dtype=np.float32).reshape(-1, 2).T.copy()


class Models:
    def __init__(self):
        import torch
        import whisperx
        from demucs.api import Separator
        self.torch, self.whisperx = torch, whisperx
        total = torch.cuda.get_device_properties(0).total_memory
        torch.cuda.set_per_process_memory_fraction(min(1.0, VRAM_CAP_GIB * 2**30 / total))
        self.sep = Separator(model=DEMUCS_MODEL, device="cuda", progress=False)
        self.align_model, self.meta = whisperx.load_align_model(
            language_code="en", device="cuda", model_name=ALIGN_MODEL)

    def vocals16k(self, audio_path):
        import torchaudio.functional as AF
        wav = self.torch.from_numpy(decode(audio_path, self.sep.samplerate))
        with self.torch.no_grad():
            _, stems = self.sep.separate_tensor(wav, self.sep.samplerate)
            v = stems["vocals"].mean(dim=0)
            v = AF.resample(v.cuda(), self.sep.samplerate, SR_ALIGN)
        return v.float().cpu().numpy()

    def line_starts(self, vocals, texts):
        """Aligned start (seconds) per lyric line, None where nothing aligned."""
        dur = len(vocals) / SR_ALIGN
        r = self.whisperx.align([{"start": 0.0, "end": dur, "text": " ".join(texts)}],
                                self.align_model, self.meta, vocals, "cuda",
                                return_char_alignments=False)
        words = [w for s in r["segments"] for w in s.get("words", [])]
        # Map words back to lines by matching characters (spaces removed). Don't count words:
        # WhisperX's sentence splitter can cut inside a token and even repeat a character at the
        # cut ("(Us?)," came back as "(Us?)" + "),"), so counts and positions drift.
        lyr, lyr_line = [], []
        for li, t in enumerate(texts):
            for ch in t.replace(" ", ""):
                lyr.append(ch)
                lyr_line.append(li)
        al, al_word = [], []
        for wi, w in enumerate(words):
            for ch in w["word"].replace(" ", ""):
                al.append(ch)
                al_word.append(wi)
        sm = difflib.SequenceMatcher(None, "".join(al), "".join(lyr), autojunk=False)
        word_line = {}
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                word_line.setdefault(al_word[blk.a + k], lyr_line[blk.b + k])
        if sum(b.size for b in sm.get_matching_blocks()) < 0.98 * len(lyr):
            raise RuntimeError("aligned text does not match the lyrics")
        out = [None] * len(texts)
        for wi, w in enumerate(words):
            li = word_line.get(wi)
            if li is not None and "start" in w:
                out[li] = w["start"] if out[li] is None else min(out[li], w["start"])
        self.torch.cuda.empty_cache()
        return out


# ---------- lrc ----------

def parse(raw_text):
    """Returns (lines, timed) where lines = raw lines and timed = [(index, seconds, text)] for
    lines that carry lyric text."""
    lines = raw_text.split("\n")
    timed = []
    for i, raw in enumerate(lines):
        m = TAG.match(raw.strip())
        if m and m.group(3).strip():
            timed.append((i, int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()))
    return lines, timed


def rebuild(lines, new_times, applied):
    """Same lines, new timestamps: lyric lines from new_times, blank timed lines moved by applied."""
    out = []
    for i, raw in enumerate(lines):
        m = TAG.match(raw.strip())
        if not m:
            out.append(raw)
        elif i in new_times:
            out.append(f"{fmt(new_times[i])} {m.group(3).strip()}")
        else:  # blank timed line (instrumental break): keep the trailing-space style
            t = int(m.group(1)) * 60 + float(m.group(2)) + applied
            out.append(fmt(t) + (" " if raw.endswith(" ") else ""))
    return "\n".join(out)


def judge(timed, aligned):
    """Safety rule. Returns (verdict, shift, agree, {line_index: new_time} or None)."""
    d = [a - t for (_, t, _), a in zip(timed, aligned) if a is not None]
    if len(d) < MIN_LINES:
        return "kept:few-lines", None, None, None
    shift = statistics.median(d)
    agree = sum(abs(x - shift) <= BAND for x in d) / len(timed)
    if agree < AGREE or abs(shift) > MAX_SHIFT:
        return "kept:disagree", shift, agree, None
    new = {}
    for (i, t, _), a in zip(timed, aligned):
        base = a if a is not None and abs(a - t - shift) <= BAND else t + shift
        new[i] = base - LEAD
    return "fixed", shift, agree, new


def find_audio(lrc_path):
    stem = lrc_path[:-4]
    for ext in AUDIO_EXTS:
        if os.path.exists(stem + ext):
            return stem + ext
    # Case-insensitive fallback: Fabolous "Real Talk" files are ".Mp3" (17 lyrics never re-timed).
    d, base = os.path.dirname(stem), os.path.basename(stem).lower()
    try:
        for f in sorted(os.listdir(d)):
            low = f.lower()
            if low.startswith(base) and low[len(base):] in AUDIO_EXTS:
                return os.path.join(d, f)
    except OSError:
        pass
    return None


def write_atomic(path, text):
    mode = os.stat(path).st_mode & 0o777
    tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".retime-tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# ---------- plex ----------

def plex_token():
    try:
        m = re.search(r'PlexOnlineToken="([^"]+)"', open(PLEX_PREFS, errors="replace").read())
        return m.group(1) if m else None
    except OSError:
        return None


def plex_refresh(url, token, folder, root, plex_root):
    path = plex_root + folder[len(root):]
    req = urllib.request.Request(f"{url}/library/sections/3/refresh?force=1&path=" + urllib.parse.quote(path),
                                 headers={"X-Plex-Token": token} if token else {})
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:  # rescans are best effort; Plex's own periodic scan catches up
        log(f"plex refresh failed for {folder}: {e}")


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", default="/mnt/media/music")
    ap.add_argument("--apply", action="store_true", help="write files (default: dry run)")
    ap.add_argument("--home", default=os.path.expanduser("~/lyrics-retime"))
    ap.add_argument("--limit", type=int, default=0, help="stop after N songs processed")
    ap.add_argument("--only", help="process just this .lrc (ignores state)")
    # Off by default: Plex reads an existing .lrc from disk each time lyrics are requested, so
    # re-timed files show without a rescan. And every Music scan makes Plex re-queue all ~670
    # artists for a metadata refresh; per-album rescans piled 16k items into that queue (Dec 3)
    # and stalled every other refresh on the server.
    ap.add_argument("--plex", default="", help="Plex URL for folder rescans after each album (default: none)")
    ap.add_argument("--plex-root", default="/data/media", help="Plex's path for --root's parent /mnt/media")
    ap.add_argument("--no-pause", action="store_true", help="don't pause for game streams")
    a = ap.parse_args()

    os.makedirs(os.path.join(a.home, "backup"), exist_ok=True)
    db = open_state(os.path.join(a.home, "state.db"))
    root = os.path.realpath(a.root)
    media_root = os.path.dirname(root)  # /mnt/media
    token = plex_token() if a.plex and a.apply else None

    if a.only:
        todo = [a.only]
    else:
        log(f"scanning {root}")
        todo = []
        for d, _, files in os.walk(root):
            todo += [os.path.join(d, f) for f in sorted(files) if f.endswith(".lrc") and not f.startswith(".")]
        todo.sort()
    known = {(r[0], r[1]) for r in db.execute("SELECT hash, path FROM judged")}
    # content we wrote: recognised at any path, so a re-timed file renamed by Lidarr isn't redone
    ours = {r[0] for r in db.execute("SELECT hash FROM judged WHERE verdict = 'fixed'")}
    handled = lambda h, p: (h, p) in known or h in ours
    cache = {r[0]: r[1:] for r in db.execute("SELECT path, mtime_ns, size, hash FROM seen")}
    stats = {k: 0 for k in ("seen", "already", "fixed", "kept", "skipped", "error")}
    queue = []
    for p in todo:
        stats["seen"] += 1
        try:
            st = os.stat(p)
            c = cache.get(p)
            if c and c[0] == st.st_mtime_ns and c[1] == st.st_size:
                h = c[2]
            else:
                h = sha1(open(p, "rb").read())
                if a.apply:
                    db.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?)", (p, st.st_mtime_ns, st.st_size, h))
        except OSError as e:
            log(f"UNREADABLE {p}: {e}")
            stats["skipped"] += 1
            continue
        if not a.only and (handled(h, p) or not error_ok_to_retry(db, p, h)):
            stats["already"] += 1
            continue
        queue.append((p, h))
    if a.apply:
        db.commit()
    log(f"{len(queue)} to do, {stats['already']} already handled, {stats['seen']} .lrc seen"
        + ("" if a.apply else "  [DRY RUN]"))
    if not queue:
        print(json.dumps(stats))
        return 0

    models = Models()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    pending_dirs, last_dir = set(), None

    def prep(item):  # separation for the next song runs while the current one aligns
        p, h = item
        audio = find_audio(p)
        if not audio:
            return item, None, "no audio file beside it"
        try:
            v = models.vocals16k(audio)
        except Exception as e:
            models.torch.cuda.empty_cache()
            return item, None, f"separation: {e!r}"
        if len(v) / SR_ALIGN > MAX_SECONDS:
            return item, None, "too-long"
        return item, v, None

    def handle(p, h_scan, vocals, err):
        rel = p[len(root) + 1:]
        # Re-read now: a bulk run takes days, and meanwhile Lidarr renames/moves files and the
        # nightly lrclib job rewrites them. Never write timing computed for old text.
        try:
            raw = open(p, "rb").read()
        except FileNotFoundError:
            stats["skipped"] += 1
            log(f"GONE  (moved/renamed since scan; a later run picks up the new path) {rel}")
            return
        h = sha1(raw)
        if h != h_scan and handled(h, p):
            stats["already"] += 1
            return
        shift = agree = None
        try:
            lines, timed = parse(raw.decode("utf-8"))
            if err == "too-long":
                verdict = "kept:too-long"
            elif err:
                raise RuntimeError(err)
            elif any(MULTI_TAG.match(l.strip()) for l in lines):
                verdict = "kept:multi-timestamp-lines"
            elif len(timed) < MIN_LINES:
                verdict = "kept:few-lines"
            else:
                texts = [" ".join(t.split()) for _, _, t in timed]
                verdict, shift, agree, new = judge(timed, models.line_starts(vocals, texts))
        except Exception as e:
            models.torch.cuda.empty_cache()  # give an OOM'd song's memory back to the other GPU users
            stats["error"] += 1
            if a.apply:
                note_error(db, p, h, repr(e))
            log(f"ERROR {rel}: {e!r}"[:400])
            return
        if verdict != "fixed":
            stats["kept"] += 1
            log(f"KEPT  {verdict[5:]:22} {rel}")
            if a.apply:
                mark(db, h, p, verdict, shift, agree)
                known.add((h, p))
            return
        out = rebuild(lines, new, shift - LEAD)
        stats["fixed"] += 1
        log(f"FIXED shift {shift:+.2f}s agree {agree:4.0%}   {rel}")
        if not a.apply:
            return
        bak = os.path.join(a.home, "backup", rel)
        if not os.path.exists(bak):  # first original only, never overwritten
            os.makedirs(os.path.dirname(bak), exist_ok=True)
            shutil.copy2(p, bak)
        write_atomic(p, out)
        h_out = sha1(out.encode("utf-8"))
        mark(db, h, p, "original", shift, agree)
        mark(db, h_out, p, "fixed", shift, agree)
        known.update(((h, p), (h_out, p)))
        ours.add(h_out)
        remember(db, p, h_out)
        pending_dirs.add(os.path.dirname(p))

    done = 0
    wait_for_gpu(not a.no_pause)
    fut = pool.submit(prep, queue[0])
    for k in range(len(queue)):
        (p, h), vocals, err = fut.result()
        if k + 1 < len(queue) and (not a.limit or done + 1 < a.limit):
            wait_for_gpu(not a.no_pause)
            fut = pool.submit(prep, queue[k + 1])
        handle(p, h, vocals, err)
        if a.apply:
            db.commit()
        done += 1
        d = os.path.dirname(p)
        if a.plex and last_dir and d != last_dir and last_dir in pending_dirs:
            plex_refresh(a.plex, token, last_dir, media_root, a.plex_root)  # album finished
            pending_dirs.discard(last_dir)
        last_dir = d
        if a.limit and done >= a.limit:
            break
    if a.apply and a.plex:
        for d in sorted(pending_dirs):
            plex_refresh(a.plex, token, d, media_root, a.plex_root)
    pool.shutdown(wait=True, cancel_futures=True)
    log("done " + json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
