#!/usr/bin/env python3
"""Tidy the chapter markers of AI-read audiobooks (ebook2audiobook output) in Audiobookshelf.

WHY THIS EXISTS (2026-12-21): ebook2audiobook makes one chapter per file inside the epub and names
it from that file's first line of text. Real ebooks often have a separate tiny "heading" file in
front of each chapter, so the .m4b came out with 20-40 chapters where the book has half that, a
2-second "Chapter 1 - The Boy Who Lived" marker in front of the real chapter, and titles like
"T HE F OUR A GREEMENTS; [break]Wisdom Book DON M IGUEL..." The audio is fine; only the markers are
bad. This script rewrites ONLY the chapter list (ffmpeg -c copy, audio verified bit-identical
before the file is swapped in) and then makes Audiobookshelf use the new chapters.

WHAT IT DOES TO A BOOK
  * chapters shorter than TINY seconds are merged into the chapter that follows them
  * titles are cut at the first ';' or '[break]' and tidied (spaced capitals, ALL CAPS, 'two' -> '2.')
  * a run of tiny chapters at the very start becomes one "Opening" chapter

WHICH BOOKS IT TOUCHES: only files with at least one chapter title containing "[break]", which is
what ebook2audiobook leaves behind. Human-read (Audible-style) files never have it, so they are
left alone, and a fixed file has none left, so a second run does nothing. Do not "simplify" this
test into "any book with tiny chapters": that would start editing human-read books.

SAFETY: audio md5 must match, duration must match, the old chapter list is saved to
~/audiobook-chapter-fix/ (restore = rebuild the file with those chapters), files modified in the
last 10 minutes are skipped (a conversion may still be copying), temp files live OUTSIDE the
library so Audiobookshelf never sees a half-written .m4b.

  audiobook_chapterfix.py                 dry run, whole library
  audiobook_chapterfix.py --apply         fix everything that needs it
  audiobook_chapterfix.py --apply --only 'Four Agreements'   (substring of the path)
Cron (production): */30 * * * * flock -n /tmp/chapterfix.lock python3 -I ~/mediahub-configs/scripts/audiobook_chapterfix.py --apply
Needs scripts/audiobookshelf.env (ABS_URL, ABS_API_KEY) and the Caddy root cert for TLS.
"""
import argparse
import json
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path('/mnt/media/audiobooks/bookshelf')
TMP = Path('/mnt/media/audiobooks/.tmp-chapterfix')
LEDGER = Path.home() / 'audiobook-chapter-fix'
ENV = Path(__file__).resolve().parent / 'audiobookshelf.env'
CACERT = '/srv/docker/caddy/caddy-root.crt'
TINY = 15.0          # seconds
SETTLE = 600         # skip files touched in the last 10 minutes
NUM = {w: str(i) for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve'.split())}


def clean(title):
    t = re.split(r';|\[break\]', title)[0].strip()
    num = None
    m = re.match(r'^(%s)\s+(.*)$' % '|'.join(NUM), t, re.I)
    if m:
        num, t = NUM[m.group(1).lower()], m.group(2)
    t = re.sub(r'\b([A-Za-z])((?: [A-Za-z]){2,})\b', lambda m: m.group(0).replace(' ', ''), t)   # I N T R O
    t = re.sub(r"(?<![\w'\u2019])([A-Z]) ([A-Z]{2,})\b", r'\1\2', t)                              # T HE (not DON'T MAKE)
    if len(t) > 3 and sum(c.isupper() for c in t) > sum(c.islower() for c in t):
        t = ' '.join(w[:1].upper() + w[1:].lower() for w in t.split(' '))      # not str.title(): it makes "Don’T"
        t = re.sub(r'(?<=\w )(Of|The|And|To|In|A)\b', lambda m: m.group(0).lower(), t)
    t = t[:1].upper() + t[1:]
    return '%s. %s' % (num, t) if num else t


def is_sentence(t):
    """A title that is really the first line of the chapter text, not a heading."""
    return not re.match(r'(?i)chapter\s+\d+', t) and (len(t) > 60 or t.rstrip().endswith(('.', ',', '!', '?')))


def needs_fix(chapters):
    return any('[break]' in c['t'] for c in chapters)


def hint(raw):
    """First few words of the chapter text, for chapters that have no usable heading."""
    raw = re.sub(r"(?<![\w'\u2019])([A-Z]) ([A-Z]{2,})\b", r'\1\2', raw)
    words = re.sub(r'\[break\]|;', ' ', raw).split()[:6]
    return (' '.join(words) + '\u2026') if words else ''


def plan(ch):
    """ch: [{'t': title, 's': start_ms, 'e': end_ms}] -> new list of {'t','s','e'}.

    A heading that is really a sentence (or empty) is NOT used as a title: such chapters are called
    "Section N: first words..." so the list stays navigable without pretending to know the book's numbering."""
    for c in ch:
        c['dur'] = (c['e'] - c['s']) / 1000.0
    out, n, i, pend = [], len(ch), 0, []
    run = []
    while i < n and ch[i]['dur'] < TINY and i < n - 1:
        run.append(i)
        i += 1
    if run:
        head = run[-1] if re.match(r'(?i)(chapter\s+\d+|part\s)', ch[run[-1]]['t']) else None
        front = run[:-1] if head is not None else run
        if front:
            out.append({'t': 'Opening', 's': ch[front[0]]['s']})
        pend = [head] if head is not None else []
    squash = lambda s: re.sub(r'\W', '', s.lower())
    while i < n:
        c = ch[i]
        if c['dur'] < TINY and i < n - 1:
            pend.append(i)
            i += 1
            continue
        body = clean(c['t'])
        body = None if (not body or is_sentence(body)) else body
        head = clean(ch[pend[-1]]['t']) if pend else ''
        head = head if head and not is_sentence(head) else None
        if head and body:
            title = head if squash(body) in squash(head) else (body if head.lower() in body.lower() else head + ': ' + body)
        else:
            title = head or body
        if not title:
            h = hint(c['t'] if clean(c['t']) == '' or is_sentence(clean(c['t'])) else '')
            title = 'Section %d' % (len(out) + 1) + (': ' + h if h else '')
        out.append({'t': title, 's': ch[pend[0]]['s'] if pend else c['s']})
        pend = []
        i += 1
    if pend:
        out.append({'t': clean(ch[pend[0]]['t']) or 'Section %d' % (len(out) + 1), 's': ch[pend[0]]['s']})
    end = ch[-1]['e']
    for k, x in enumerate(out):
        x['e'] = out[k + 1]['s'] if k + 1 < len(out) else end
    return out


def probe(path):
    j = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_chapters', '-show_format', '-of', 'json', str(path)]))
    ch = [{'t': c.get('tags', {}).get('title', ''), 's': round(float(c['start_time']) * 1000), 'e': round(float(c['end_time']) * 1000)}
          for c in j['chapters']]
    return ch, float(j['format']['duration'])


def esc(s):
    return re.sub(r'([\\=;#])', r'\\\1', s)


def audio_md5(path):
    return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a', '-c', 'copy', '-f', 'md5', '-'], text=True).strip()


def rewrite(path, new):
    """Write the file with new chapters to TMP, verify, swap in. Returns the tmp path used."""
    TMP.mkdir(parents=True, exist_ok=True)
    tmp = TMP / ('fix-%d.m4b' % int(time.time()))
    meta = ';FFMETADATA1\n' + ''.join('[CHAPTER]\nTIMEBASE=1/1000\nSTART=%d\nEND=%d\ntitle=%s\n' % (x['s'], x['e'], esc(x['t'])) for x in new)
    mfile = tmp.with_suffix('.meta')
    mfile.write_text(meta)
    try:
        subprocess.check_call(['ffmpeg', '-v', 'error', '-y', '-i', str(path), '-i', str(mfile), '-map', '0:a', '-map', '0:v?',
                               '-map_metadata', '0', '-map_chapters', '1', '-c', 'copy', '-disposition:v:0', 'attached_pic',
                               '-f', 'mp4', str(tmp)])
        ch2, d2 = probe(tmp)
        _, d1 = probe(path)
        if len(ch2) != len(new) or abs(d1 - d2) > 0.5:
            raise RuntimeError('verification failed: %d chapters (want %d), duration %.1f vs %.1f' % (len(ch2), len(new), d2, d1))
        if audio_md5(path) != audio_md5(tmp):
            raise RuntimeError('audio checksum differs; file left untouched')
        stage = path.with_name(path.name + '.chapterfix')       # same folder so the swap is one rename
        shutil.copyfile(tmp, stage)
        stage.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
        mfile.unlink(missing_ok=True)


class Abs:
    def __init__(self):
        e = dict(l.strip().split('=', 1) for l in ENV.read_text().splitlines() if '=' in l and not l.startswith('#'))
        self.url, self.key = e['ABS_URL'].strip('"\'').rstrip('/'), e['ABS_API_KEY'].strip('"\'')
        self.ctx = ssl.create_default_context(cafile=CACERT)
        self.lib = next(l['id'] for l in self.call('/api/libraries')['libraries'] if l['name'] == 'Audiobooks')

    def call(self, path, body=None, method=None):
        r = urllib.request.Request(self.url + path, method=method or ('POST' if body is not None else 'GET'),
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        return json.load(urllib.request.urlopen(r, context=self.ctx, timeout=120))

    def items(self):
        return {i['relPath']: i['id'] for i in self.call('/api/libraries/%s/items?limit=0' % self.lib)['results']}

    def push_chapters(self, item_id):
        self.call('/api/items/%s/scan' % item_id, method='POST')
        af = self.call('/api/items/%s' % item_id)['media']['audioFiles'][0]['chapters']
        self.call('/api/items/%s/chapters' % item_id, {'chapters': [{'id': k, 'start': c['start'], 'end': c['end'], 'title': c['title']} for k, c in enumerate(af)]})
        return len(af)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--only', default='')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--restore', default='', help='relative path of a book: put back the chapters saved before the fix')
    a = ap.parse_args(argv)
    if a.restore:
        p = ROOT / a.restore
        old = json.loads((LEDGER / (a.restore.replace('/', '__') + '.chapters.json')).read_text())
        rewrite(p, old)
        api = Abs()
        item = api.items().get(str(p.parent.relative_to(ROOT)))
        print('restored', a.restore, '->', len(old), 'chapters', '(ABS updated: %s)' % api.push_chapters(item) if item else '')
        return 0
    todo = []
    for p in sorted(ROOT.rglob('*.m4b')):
        if a.only and a.only not in str(p):
            continue
        if time.time() - p.stat().st_mtime < SETTLE:
            continue
        try:
            ch, _ = probe(p)
        except Exception as e:          # unreadable file: report, never touch
            print('SKIP unreadable', p, e)
            continue
        if ch and needs_fix(ch):
            todo.append((p, ch, plan([dict(c) for c in ch])))
    print('%d book(s) need chapter fixes' % len(todo))
    for p, ch, new in todo:
        print('  %2d -> %2d  %s' % (len(ch), len(new), p.relative_to(ROOT)))
    if not a.apply:
        return 0
    api = Abs()
    items = api.items()
    LEDGER.mkdir(parents=True, exist_ok=True)
    fails = 0
    for p, ch, new in todo[:a.limit or None]:
        rel = str(p.relative_to(ROOT))
        try:
            (LEDGER / (rel.replace('/', '__') + '.chapters.json')).write_text(json.dumps(ch, ensure_ascii=False, indent=1))
            rewrite(p, new)
            item = items.get(str(p.parent.relative_to(ROOT)))
            n = api.push_chapters(item) if item else None
            print('FIXED', rel, '->', len(new), 'chapters', '(ABS updated)' if item else '(not in ABS yet; its scan will read them)')
        except Exception as e:
            fails += 1
            print('FAILED', rel, e)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
