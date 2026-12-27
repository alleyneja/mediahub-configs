#!/usr/bin/env python3
"""Tag the language of audio tracks that have none (mediahub-issues #112). Runs on i7.

Why: ~1,000 files have audio tracks with no language tag. Sonarr/Radarr then cannot tell what the audio is,
and the subtitle checker's "does this file have English audio" test had to guess (it gave ~270 false alerts).

Three steps, each safe to rerun:
  scan   OUT.json            list files Sonarr/Radarr show with no audio language; read their real tracks
                             (ffprobe) and sort into candidate / review / stale / missing.  READ-ONLY.
  check  SCAN.json OUT.jsonl for each MKV candidate, ask SubGen (Whisper) what language 2 samples of 30 s are.
                             Decide "tag eng" ONLY if both say English; everything else goes to review.  READ-ONLY.
  recheck DECISIONS.jsonl OUT.jsonl
                             sample the files `check` held back at 5 more positions; tag if English is at least
                             5 of 7 samples (noise is often called a random language).  READ-ONLY.
  apply  OUT.jsonl [--write] [--limit N]
                             print what would change; with --write set language=eng in the file HEADER with
                             mkvpropedit (no re-encode, no re-mux) and log every old value so it can be undone.
  undo   LOG.jsonl [--write] put the old values back.

A track is only tagged when: the title is English-original in Sonarr/Radarr, every non-commentary track is
untagged, there are at most 2 of them, the container is MKV, and Whisper hears English at two different points.
The file must also be unchanged since it was checked. Anything else is listed for a human, never guessed.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import uuid
from collections import Counter

MAP = {'/data/movies/': '/mnt/media/movies/', '/data/tv/': '/mnt/media/tv/'}
SUBGEN = 'http://100.121.244.45:9000/detect-language'
SSH_R9 = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'HostKeyAlias=192.168.0.149', 'jay@192.168.0.22']
MIN_FREE_MIB = 6144           # stop checking if r9's GPU has less free: the book conversions come first
RECHECK_POINTS = (0.10, 0.40, 0.50, 0.75, 0.85)  # extra samples for files held back by `check`
SAMPLE_POINTS = (0.25, 0.60)  # fractions of the file; both must hear English
LOG = os.path.expanduser('~/logs/audio-lang-tag.jsonl')


# ---------- pure decisions (unit tested) ----------

def classify(tracks, original_language, path):
    """(verdict, why) for one file, from its ffprobe tracks and the title's original language."""
    real = [t for t in tracks if not t['commentary']]
    untagged = [t for t in real if t['lang'] in ('', 'und')]
    if not real:
        return 'review', 'no audio tracks'
    if not untagged:
        return 'stale', 'every real audio track already has a language'
    if original_language != 'English':
        return 'review', f'original language is {original_language}, not English'
    if len(untagged) != len(real):
        return 'review', 'mix of tagged and untagged tracks'
    if len(untagged) > 2:
        return 'review', f'{len(untagged)} untagged tracks'
    if not path.lower().endswith('.mkv'):
        return 'review', 'container is not MKV; a header-only tag is not possible'
    return 'candidate', 'English-original, all real tracks untagged'


def decide(heard):
    """heard: language codes Whisper returned for each sample. Tag only when every sample is English."""
    if heard and all(h == 'en' for h in heard):
        return 'tag', 'every sample is English'
    return 'review', f'Whisper heard {heard}, not English at every sample'


def decide_recheck(heard, need=5):
    """heard: every sample so far (original two plus the extra ones). Whisper often calls silence, music or a
    cartoon noise a random language, so require English to be the clear majority rather than unanimous."""
    en = sum(1 for h in heard if h == 'en')
    if en >= need:
        return 'tag', f'{en} of {len(heard)} samples are English'
    return 'review', f'only {en} of {len(heard)} samples are English'


def mkvpropedit_args(path, audio_positions):
    """audio_positions: 1-based positions among the AUDIO tracks (mkvpropedit's track:aN)."""
    args = ['mkvpropedit', path]
    for n in audio_positions:
        args += ['--edit', f'track:a{n}', '--set', 'language=eng']
    return args


# ---------- reading ----------

def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries',
                        'stream=index,codec_name,channels:stream_tags=language,title:stream_disposition=comment:format=duration',
                        '-of', 'json', path], capture_output=True, text=True, timeout=120)
    d = json.loads(r.stdout or '{}')
    tracks = []
    for pos, s in enumerate(d.get('streams', []), 1):
        tags = s.get('tags') or {}
        title = tags.get('title') or ''
        tracks.append({'index': s['index'], 'audio_pos': pos, 'codec': s.get('codec_name'), 'ch': s.get('channels'),
                       'lang': (tags.get('language') or '').lower(), 'title': title,
                       'commentary': bool(s.get('disposition', {}).get('comment')) or 'commentary' in title.lower()})
    return tracks, float((d.get('format') or {}).get('duration') or 0)


def arr_get(name, port, path):
    key = subprocess.run(['docker', 'exec', name, 'sh', '-c', "sed -n 's:.*<ApiKey>\\(.*\\)</ApiKey>.*:\\1:p' /config/config.xml"],
                         capture_output=True, text=True, check=True).stdout.strip()
    r = subprocess.run(['docker', 'exec', name, 'curl', '-s', '-m', '120', '-H', f'X-Api-Key: {key}',
                        f'http://127.0.0.1:{port}/api/v3/{path}'], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def host_path(p):
    for a, b in MAP.items():
        if p.startswith(a):
            return b + p[len(a):]
    return p


def cmd_scan(out):
    rows = []
    for m in arr_get('radarr', 7878, 'movie'):
        f = m.get('movieFile')
        if f and not ((f.get('mediaInfo') or {}).get('audioLanguages') or '').strip():
            rows.append({'kind': 'movie', 'title': f"{m['title']} ({m.get('year')})",
                         'orig': (m.get('originalLanguage') or {}).get('name', '?'), 'path': host_path(f['path'])})
    for s in arr_get('sonarr', 8989, 'series'):
        for f in arr_get('sonarr', 8989, f"episodefile?seriesId={s['id']}"):
            if not ((f.get('mediaInfo') or {}).get('audioLanguages') or '').strip():
                rows.append({'kind': 'episode', 'title': s['title'],
                             'orig': (s.get('originalLanguage') or {}).get('name', '?'), 'path': host_path(f['path'])})
    print(f'{len(rows)} files with no audio language in Sonarr/Radarr', flush=True)
    for r in rows:
        if not os.path.isfile(r['path']):
            r.update(verdict='missing', why='file not found', tracks=[])
            continue
        try:
            r['tracks'], _ = probe(r['path'])
            r['verdict'], r['why'] = classify(r['tracks'], r['orig'], r['path'])
        except Exception as e:  # noqa: BLE001 - report and carry on
            r.update(verdict='review', why=f'ffprobe failed: {e}', tracks=[])
    json.dump(rows, open(out, 'w'), indent=1)
    print(Counter(r['verdict'] for r in rows))
    print('review reasons:', Counter(r['why'] for r in rows if r['verdict'] == 'review').most_common(8))


# ---------- checking with Whisper ----------

def free_mib():
    r = subprocess.run(SSH_R9 + ['nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits'], capture_output=True, text=True)
    return int(r.stdout.strip().splitlines()[0])


def sample(path, track_index, start):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-ss', str(int(start)), '-i', path, '-map', f'0:{track_index}', '-t', '30',
                        '-ac', '1', '-ar', '16000', '-f', 'wav', '-'], capture_output=True, timeout=180)
    return r.stdout


def detect(wav):
    b = uuid.uuid4().hex
    body = (f'--{b}\r\nContent-Disposition: form-data; name="audio_file"; filename="s.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode() \
        + wav + f'\r\n--{b}--\r\n'.encode()
    req = urllib.request.Request(SUBGEN + '?encode=true&detect_lang_length=30&detect_lang_offset=0', data=body,
                                 headers={'Content-Type': f'multipart/form-data; boundary={b}'})
    return json.loads(urllib.request.urlopen(req, timeout=300).read()).get('language_code')


def cmd_check(scan, out, limit=None):
    done = set()
    if os.path.exists(out):
        done = {json.loads(line)['path'] for line in open(out) if line.strip()}
    todo = [r for r in json.load(open(scan)) if r['verdict'] == 'candidate' and r['path'] not in done]
    if limit:
        todo = todo[:limit]
    print(f'{len(todo)} files to check ({len(done)} already done)', flush=True)
    with open(out, 'a') as fh:
        for i, r in enumerate(todo, 1):
            real = [t for t in r['tracks'] if not t['commentary'] and t['lang'] in ('', 'und')]
            try:
                _, dur = probe(r['path'])
                st = os.stat(r['path'])
                heard = [detect(sample(r['path'], real[0]['index'], dur * p)) for p in SAMPLE_POINTS]
                action, why = decide(heard)
            except Exception as e:  # noqa: BLE001
                heard, action, why = [], 'review', f'check failed: {e}'
            rec = {'path': r['path'], 'title': r['title'], 'heard': heard, 'action': action, 'why': why,
                   'positions': [t['audio_pos'] for t in r['tracks'] if not t['commentary'] and t['lang'] in ('', 'und')],
                   'size': st.st_size, 'mtime': st.st_mtime}
            fh.write(json.dumps(rec) + '\n')
            fh.flush()
            if i % 25 == 0:
                free = free_mib()
                print(f'{i}/{len(todo)} checked, GPU free {free} MiB', flush=True)
                while free < MIN_FREE_MIB:  # a book conversion needs the GPU: wait, do not compete
                    print(f'GPU free {free} MiB < {MIN_FREE_MIB}; waiting 5 min', flush=True)
                    time.sleep(300)
                    free = free_mib()
    print('check finished')


def cmd_recheck(decisions, out):
    """Sample the files `check` held back at more positions. Same record format, so `apply` takes the output."""
    recs = [json.loads(line) for line in open(decisions) if line.strip()]
    todo = [r for r in recs if r['action'] == 'review' and r.get('heard')]
    print(f'{len(todo)} held files to re-sample', flush=True)
    with open(out, 'a') as fh:
        for r in todo:
            try:
                tracks, dur = probe(r['path'])
                real = [t for t in tracks if not t['commentary'] and t['lang'] in ('', 'und')]
                st = os.stat(r['path'])
                heard = r['heard'] + [detect(sample(r['path'], real[0]['index'], dur * p)) for p in RECHECK_POINTS]
                action, why = decide_recheck(heard)
                positions = [t['audio_pos'] for t in real]
            except Exception as e:  # noqa: BLE001
                heard, action, why, positions, st = r['heard'], 'review', f'recheck failed: {e}', r['positions'], os.stat(r['path'])
            fh.write(json.dumps({**r, 'heard': heard, 'action': action, 'why': why, 'positions': positions,
                                 'size': st.st_size, 'mtime': st.st_mtime}) + '\n')
            fh.flush()
            print(action, heard, os.path.basename(r['path']), flush=True)


# ---------- writing ----------

def log(rec):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, 'a') as fh:
        fh.write(json.dumps({'t': time.strftime('%F %T'), **rec}) + '\n')


def cmd_apply(decisions, write=False, limit=None):
    recs = [json.loads(line) for line in open(decisions) if line.strip()]
    todo = [r for r in recs if r['action'] == 'tag']
    print(f"{len(todo)} files to tag, {len(recs) - len(todo)} left for review", flush=True)
    done = skipped = 0
    for r in todo[:limit] if limit else todo:
        p = r['path']
        try:
            st = os.stat(p)
        except OSError:
            print('SKIP missing', p)
            skipped += 1
            continue
        if st.st_size != r['size'] or abs(st.st_mtime - r['mtime']) > 1:
            print('SKIP changed since it was checked', p)
            skipped += 1
            continue
        tracks, _ = probe(p)
        now = [t['audio_pos'] for t in tracks if not t['commentary'] and t['lang'] in ('', 'und')]
        if now != r['positions']:
            print('SKIP tracks are not what they were', p)
            skipped += 1
            continue
        args = mkvpropedit_args(p, r['positions'])
        if not write:
            print('WOULD', ' '.join(args[:1] + [os.path.basename(p)] + args[2:]))
            continue
        before = [{'audio_pos': t['audio_pos'], 'lang': t['lang']} for t in tracks]
        res = subprocess.run(args, capture_output=True, text=True)
        after, _ = probe(p)
        ok = res.returncode in (0, 1) and all(t['lang'] == 'eng' for t in after if t['audio_pos'] in r['positions'])
        log({'path': p, 'before': before, 'positions': r['positions'], 'ok': ok, 'mkvpropedit': res.stdout[-200:] + res.stderr[-200:]})
        print('OK  ' if ok else 'FAIL', os.path.basename(p))
        done += ok
    print(f'tagged {done}, skipped {skipped}')


def cmd_undo(logfile, write=False):
    for line in open(logfile):
        rec = json.loads(line)
        if not rec.get('ok'):
            continue
        args = ['mkvpropedit', rec['path']]
        for b in rec['before']:
            if b['audio_pos'] in rec['positions']:
                args += ['--edit', f"track:a{b['audio_pos']}", '--set', f"language={b['lang'] or 'und'}"]
        print(('UNDO ' if write else 'WOULD UNDO ') + os.path.basename(rec['path']))
        if write:
            subprocess.run(args, capture_output=True)


def main(argv):
    if argv[:1] == ['scan'] and len(argv) == 2:
        return cmd_scan(argv[1])
    if argv[:1] == ['check'] and len(argv) >= 3:
        return cmd_check(argv[1], argv[2], int(argv[argv.index('--limit') + 1]) if '--limit' in argv else None)
    if argv[:1] == ['recheck'] and len(argv) == 3:
        return cmd_recheck(argv[1], argv[2])
    if argv[:1] == ['apply'] and len(argv) >= 2:
        return cmd_apply(argv[1], '--write' in argv, int(argv[argv.index('--limit') + 1]) if '--limit' in argv else None)
    if argv[:1] == ['undo'] and len(argv) >= 2:
        return cmd_undo(argv[1], '--write' in argv)
    print(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
