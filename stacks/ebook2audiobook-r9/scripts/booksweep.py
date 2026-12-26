#!/usr/bin/env python3
"""Give every Calibre EPUB an audiobook. One run converts at most one book (cron, under flock).

    booksweep.py              one run
    booksweep.py --dry-run    print each book's decision; writes and posts nothing
    booksweep.py --summary    post the day's finished, held and failed books
    booksweep.py --approve ID clear a hold and trust that file
    booksweep.py --retry ID   forget a book's failures

Runs on mediahub-r9. Calibre's metadata.db is copied before reading, never opened in place (the
pool cannot mmap). Spec: docs/superpowers/specs/2026-12-20-ebook-library-and-auto-audiobooks-design.md
"""
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from bookcheck import check_text, has_audiobook, norm_author, norm_title

HERE = Path(__file__).resolve().parent
LIBRARY = '/mnt/media/ebooks/calibre-library'
VOICE_NAME = 'Eric'  # folder suffix; keep in step with KOKORO_VOICE_ENG in docker-compose.yml (George before 2026-12-21)
AUDIOBOOKS = Path('/mnt/media/audiobooks/bookshelf')
STAGING = Path('/srv/docker/ebook2audiobook/ebooks')
BENCH = Path('/srv/docker/ebook2audiobook/bench')  # bench.sh keeps run.log and summary.txt per label
STATE = Path.home() / 'booksweep/state.json'
SETTLE_SECONDS = 600
MAX_ATTEMPTS = 3
MAX_COPY_ATTEMPTS = 8  # the audiobook is made; only the copy into the library fails. Cheap (seconds), so more tries, same sweep cadence
COPY_FAILED = 'the audiobook was made, but copying it into the library failed'


@dataclass
class Book:
    id: int
    title: str
    author: str
    epub: str | None
    mtime: float


def choose(books, abs_items, state, now):
    """The next book to convert, and the books newly found unfit (with the reason)."""
    held = []
    done = {(norm_title(v['title']), norm_author(v['author'])) for v in state.values()
            if v.get('status') == 'done' and 'title' in v}
    for b in sorted(books, key=lambda b: b.id):
        entry = state.get(str(b.id), {})
        status = entry.get('status')
        if status in ('held', 'failed', 'approved') and entry.get('file_mtime') != b.mtime:
            entry, status = {}, None  # a new file gets a fresh look
        if status in ('done', 'held', 'failed') or has_audiobook(b.title, b.author, abs_items):
            continue
        if (norm_title(b.title), norm_author(b.author)) in done or now - b.mtime < SETTLE_SECONDS:
            continue
        if not b.epub:
            held.append((b, 'no EPUB'))
            continue
        reason = None if status == 'approved' else check_text(b.epub, b.title, b.author, None)
        if reason:
            held.append((b, reason))
            continue
        return b, held
    return None, held


def load_env():
    env = {}
    for line in (HERE.parent / 'ebook2audiobook.env').read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k, v = line.split('=', 1)
            env[k.strip()] = v.strip().strip('"\'')
    return env


def get_json(url, headers=None, cafile=None):
    ctx = ssl.create_default_context(cafile=cafile) if url.startswith('https') else None
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=60, context=ctx) as r:
        return json.load(r)


def calibre_books():
    """Read a private copy of metadata.db (plus its WAL), so books written by any program show
    up and the live database is never opened through the pool."""
    with tempfile.TemporaryDirectory() as tmp:
        for suffix in ('', '-wal'):
            source = f'{LIBRARY}/metadata.db{suffix}'
            if not suffix or os.path.exists(source):
                shutil.copyfile(source, f'{tmp}/metadata.db{suffix}')
        db = sqlite3.connect(f'{tmp}/metadata.db')
        try:
            if db.execute('pragma quick_check').fetchone()[0] != 'ok':
                raise RuntimeError('metadata.db copy is damaged (written during the copy?); next run will retry')
            rows = db.execute("""
                select b.id, b.title, b.path,
                  (select a.name from books_authors_link l join authors a on a.id = l.author
                   where l.book = b.id order by l.id limit 1),
                  (select name from data where book = b.id and format = 'EPUB')
                from books b""").fetchall()
        finally:
            db.close()
    books = []
    for book_id, title, path, author, name in rows:
        epub = f'{LIBRARY}/{path}/{name}.epub' if name else None
        if epub and not os.path.isfile(epub):
            epub = None
        books.append(Book(book_id, title, (author or 'Unknown').replace('|', ','), epub,
                          os.path.getmtime(epub) if epub else 0.0))
    return books


def abs_audiobooks(env):
    data = get_json(f"{env['ABS_URL']}/api/libraries/{env['ABS_LIBRARY_ID']}/items?limit=0",
                    {'Authorization': f"Bearer {env['ABS_API_KEY']}"}, env.get('ABS_CACERT'))
    items = [(r['media']['metadata'].get('title') or '', r['media']['metadata'].get('authorName') or '')
             for r in data['results']]
    if not items:
        raise RuntimeError('Audiobookshelf listed no books; refusing to treat everything as missing')
    return items


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, STATE)


def post(env, text):
    req = urllib.request.Request(env['BOOKS_WEBHOOK'], data=json.dumps({'content': text[:1900]}).encode(),
                                 headers={'Content-Type': 'application/json', 'User-Agent': 'booksweep'})
    urllib.request.urlopen(req, timeout=30).close()


def prep_of(state, book_id):
    """The saved --prep options for a book, as keyword args for entry_for(). Every place that REPLACES a book's
    entry must pass this, or the options vanish (Dec 2026: holding Dante for its title-page check wiped its
    drop rule, so approving it would have converted it with the navigation pages still in)."""
    prep = state.get(str(book_id), {}).get('prep')
    return {'prep': prep} if prep else {}


def entry_for(book, **extra):
    return {'title': book.title, 'author': book.author, 'file_mtime': book.mtime, **extra}


def safe(name):
    return re.sub(r'[/\\:*?"<>|]', '_', name).strip(' .') or 'Unknown'


def busy():
    """A conversion container from a killed run, or a manual one, may still be going; bench.sh
    would wipe its working folder."""
    return bool(subprocess.run(['docker', 'ps', '-q', '-f', 'name=e2a-bench-'],
                               capture_output=True, text=True, check=True).stdout.strip())


def convert(book, prep=(), copy_only=False):
    """Exit status of the converter: 0 copied, 75 gave up waiting for the GPU, else failed.
    prep: extra prep_epub.py arguments saved for this book (--prep), e.g. ['--dropfile', 'part0001']."""
    name = f'sweep-{book.id}.epub'
    subprocess.run(['python3', '-I', str(HERE / 'prep_epub.py'), book.epub, str(STAGING / name), *prep], check=True)
    dest = AUDIOBOOKS / safe(book.author) / (safe(book.title.split(':')[0]) + ' (%s)' % VOICE_NAME)
    return subprocess.run([str(HERE / 'run_when_gpu_free.sh'), f'sweep-{book.id}', f'/app/ebooks/{name}', str(dest)],
                          env={**os.environ, 'QUIET': '1', 'MAX_WAIT_H': '6', 'COPY_ONLY': '1' if copy_only else '0'}).returncode


def failure_reason(label, bench=None):
    """Why a conversion failed, in words, from the converter's own files: bench/<label>/summary.txt and run.log.
    Why: every failure used to be saved as just "conversion failed" and the Discord post pointed at a log that did not say. Dec 2026:
    of 6 books that gave up, 2 had converted fine and only the copy into the library failed (permission denied), 3 hit an empty block,
    and 1 had a document with no text, and each retry cost ten GPU minutes. Never raises; an unreadable log gives the generic text."""
    base = Path(bench or BENCH) / label
    try:
        summary_txt = (base / 'summary.txt').read_text(errors='replace')
    except OSError:
        summary_txt = ''
    try:
        log = ''.join((base / 'run.log').read_text(errors='replace').splitlines(keepends=True)[-60:])
    except OSError:
        log = ''
    if 'exit code: 0' in summary_txt and 'output: /' in summary_txt:
        return COPY_FAILED + ' (often folder permissions); the file is still in the bench folder'
    if 'has no sentences but is marked keep' in log:
        return 'the book has an empty block (a blank or image-only section), so the converter could not combine the chapters'
    if 'No valid text found' in log:
        m = re.search(r'document #(\d+)', log)
        return 'a document in the book has no readable text' + (f' (#{m.group(1)})' if m else '')
    if 'CUDA out of memory' in log or 'OutOfMemory' in log:
        return 'the GPU ran out of memory'
    tail = [x.strip() for x in log.splitlines() if x.strip()][-1:] or ['no log found']
    return 'conversion failed: ' + tail[0][:160]


def summary(env, state):
    new = [v for v in state.values() if v.get('status') in ('done', 'held', 'failed') and not v.get('reported')]
    if not new:
        return
    parts = []
    for status, head in (('done', 'Ready in Audiobookshelf'), ('held', 'Held'), ('failed', 'Failed')):
        rows = [f"- {v['title'][:60]}" + (f" ({v['reason']})" if v.get('reason') else '')
                for v in new if v['status'] == status]
        if rows:
            parts.append(f'**{head}: {len(rows)}**\n' + '\n'.join(rows))
    chunk = ''
    for line in '\n'.join(parts).splitlines():
        if len(chunk) + len(line) > 1800:
            post(env, chunk)
            chunk = ''
        chunk += line + '\n'
    post(env, chunk)
    for v in new:
        v['reported'] = True
    save_state(state)


def main(argv):
    env, state = load_env(), load_state()
    if argv[:1] == ['--prep']:  # --prep ID [prep_epub.py args...]; no args clears it. Kept across retries and failures.
        entry = state.setdefault(argv[1], {})
        entry['prep'] = argv[2:]
        if not argv[2:]:
            entry.pop('prep')
        return save_state(state)
    if argv[:1] in (['--approve'], ['--retry']):
        entry = state.setdefault(argv[1], {})
        if not entry:  # not held yet (the sweep records holds one run at a time): take it from Calibre
            book = next((b for b in calibre_books() if str(b.id) == argv[1]), None)
            if not book:
                return print(f'no Calibre book {argv[1]}')
            entry.update(entry_for(book, status=''))
        book = next((b for b in calibre_books() if str(b.id) == argv[1]), None)
        if book:  # trust the file as it is now, not as it was when it was held
            entry.update(entry_for(book))
        entry.update(status='approved' if argv[0] == '--approve' else 'retry', attempts=0, copy_attempts=0, reason='')
        return save_state(state)
    if argv == ['--summary']:
        return summary(env, state)
    dry = argv == ['--dry-run']
    books, items, now = calibre_books(), abs_audiobooks(env), time.time()
    if dry:
        for b in sorted(books, key=lambda b: b.id):
            chosen, held = choose([b], items, state, now)
            print(b.id, 'convert' if chosen else f'held: {held[0][1]}' if held else 'skip', '|', b.title[:70])
        return
    book, held = choose(books, items, state, now)
    for b, reason in held:
        state[str(b.id)] = entry_for(b, status='held', reason=reason, **prep_of(state, b.id))
    save_state(state)
    if held:
        post(env, '**Held, not converted:**\n' + '\n'.join(f'- #{b.id} {b.title[:60]}: {r}' for b, r in held))
        for b, _ in held:
            state[str(b.id)]['reported'] = True
        save_state(state)
    if not book or busy():
        return
    print(datetime.now().isoformat(timespec='seconds'), 'converting', book.id, book.title, flush=True)
    previous = state.get(str(book.id), {})
    copy_only = str(previous.get('reason', '')).startswith(COPY_FAILED)
    try:
        rc = convert(book, previous.get('prep') or (), copy_only)
    except Exception as e:
        print(e, flush=True)
        rc = 1
    state = load_state()  # --approve/--retry may have run meanwhile
    previous = state.get(str(book.id), {})
    if rc == 0:
        state[str(book.id)] = entry_for(book, status='done', finished_at=time.time(), **prep_of(state, book.id))
    elif rc != 75:
        reason = failure_reason(f'sweep-{book.id}')
        copy_failed = reason.startswith(COPY_FAILED)
        attempts = previous.get('attempts', 0) + (0 if copy_failed else 1)
        copies = previous.get('copy_attempts', 0) + (1 if copy_failed else 0)
        limit_hit = copies >= MAX_COPY_ATTEMPTS if copy_failed else attempts >= MAX_ATTEMPTS
        status = 'failed' if limit_hit else 'approved' if previous.get('status') == 'approved' else 'retry'
        keep = {k: previous[k] for k in ('prep',) if previous.get(k)}
        state[str(book.id)] = entry_for(book, status=status, attempts=attempts, copy_attempts=copies, reason=reason, **keep)
        if status == 'failed':
            tries = copies if copy_failed else attempts
            save_state(state)  # first: a Discord outage must not reset the attempt count
            try:
                post(env, f'**Gave up** on #{book.id} {book.title[:80]} after {tries} tries: {reason}. Details on r9: /srv/docker/ebook2audiobook/bench/sweep-{book.id}/run.log')
                state[str(book.id)]['reported'] = True
            except OSError as e:
                print('could not post:', e, flush=True)  # the daily summary picks it up
    save_state(state)


if __name__ == '__main__':
    main(sys.argv[1:])
