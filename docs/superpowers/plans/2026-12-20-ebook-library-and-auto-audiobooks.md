# Automatic George audiobooks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Calibre EPUB ends up with an audiobook in Audiobookshelf, or a stated reason why not, with no manual step.

**Architecture:** A cron sweep on mediahub-r9 lists books from the Calibre content server (`http://192.168.0.21:18091`), lists audiobooks from the Audiobookshelf API, and converts one missing book per run through the existing `run_when_gpu_free.sh`. Pure matching and checking logic is kept apart from I/O.

**Tech Stack:** Python 3.12 standard library, `unittest` (r9 has no pytest), bash, cron.

**Spec:** `docs/superpowers/specs/2026-12-20-ebook-library-and-auto-audiobooks-design.md`

## Global Constraints

- Scripts live in `stacks/ebook2audiobook-r9/scripts/`. Secrets stay in `../ebook2audiobook.env` (gitignored). The repo is public: no book list, no reading preferences, no webhook URLs.
- Never open `metadata.db` through `/mnt/media`. The sweep only reads the library.
- About every 30 minutes, one conversion at a time, Kokoro `bm_george`. Streaming and other GPU jobs come first.
- Human narrator already there: skip. Mismatch: hold and report. Repeated failure: stop and report.
- Discord: `BOOKS_WEBHOOK` only. Problems when they happen, one daily summary, nothing per successful book.
- EPUB only; other formats are held. Matching errs towards reporting.

## Review Focus

- A book added with the Calibre web Upload button (which writes the database directly) must show up in the content server's list.
- Author and title spelled differently in Audiobookshelf ("J.K." / "J. K.", subtitles, "(George)") must still count as the same book.
- Two Calibre entries for one book must produce one audiobook.
- A file still being written by an import must be left for the next run.
- A run killed mid-conversion must neither mark the book done nor convert a finished one again.

---

### Task 1: Matching and text check

**Files:** Create `scripts/bookcheck.py`, `scripts/test_bookcheck.py`

**Interfaces — produces:**
- `norm_title(title: str) -> str`: lower case, no punctuation, no subtitle after `:`, no trailing `(George)`, no leading article.
- `norm_author(author: str) -> str`: lower-case letters only of the first author (`"J. K. Rowling"` -> `"jkrowling"`).
- `has_audiobook(title, author, abs_items: list[tuple[str, str]]) -> bool`
- `check_text(epub_path: str, title: str, author: str, pages: int | None) -> str | None`: `None` if it passes, else the reason.

`check_text` rules. Calibre rewrites the EPUB's metadata to match its own labels, so only the contents count:
1. The normalised title is a line (or two or three consecutive lines) of its own in the first 8 spine documents. Ignore contents pages and "also by" lists (documents matching `prep_epub.DEFAULT_DROP`).
2. The author's surname appears in the first 8 or last 3 documents.
3. The text is English (common English words far outnumber German, Spanish or French ones). Add a test with a German EPUB: a German edition has really been imported under an English label.
4. At least 5,000 words. When `pages` is known, words are within 0.5 to 2.0 times `pages * 275`.

- [ ] **Step 1: Write failing tests.** Build tiny EPUBs in a temp dir with a helper `make_epub(docs: list[str]) -> str`.

```python
self.assertEqual(norm_author("J. K. Rowling"), norm_author("J.K. Rowling"))
self.assertTrue(has_audiobook("Mastery", "Robert Greene", [("Mastery (George)", "Robert Greene")]))
self.assertTrue(has_audiobook("Dare to Lead: Brave Work", "Brené Brown", [("Dare to Lead", "Brené Brown")]))
self.assertFalse(has_audiobook("Emma", "Jane Austen", [("Emma", "Alexander McCall Smith")]))
# the three wrong files this library has really had
self.assertIsNotNone(check_text(later_book_listing_it_under_also_by, "A Court of Thorns and Roses", "Sarah J. Maas", None))
self.assertIsNotNone(check_text(azkaban, "Harry Potter and the Chamber of Secrets", "J.K. Rowling", None))
self.assertIsNotNone(check_text(essays_mentioning_it, "To Kill a Mockingbird", "Harper Lee", None))
self.assertIsNone(check_text(correct_book, "Dune", "Frank Herbert", 40))
```
- [ ] **Step 2:** `python3 -m unittest test_bookcheck` in `scripts/`: fails on import.
- [ ] **Step 3:** Implement. **Step 4:** tests pass.
- [ ] **Step 5:** Commit.

### Task 2: Quiet mode for the converter

**Files:** Modify `scripts/run_when_gpu_free.sh`

**Interfaces — produces:** with `QUIET=1` it posts nothing to Discord. Exit 0 = m4b copied, 75 = gave up waiting for the GPU, 1 = failed. Without `QUIET` it behaves as today.

- [ ] **Step 1:** Make `notify` return early under `QUIET=1`; change the give-up exit to 75.
- [ ] **Step 2:** `MIN_FREE_MIB=999999 MAX_WAIT_H=0 QUIET=1 ./run_when_gpu_free.sh t /app/ebooks/x.epub /tmp/x; echo $?` prints `75`, nothing appears in Discord.
- [ ] **Step 3:** Commit.

### Task 3: The sweep

**Files:** Create `scripts/booksweep.py`, `scripts/test_booksweep.py`

**Interfaces — consumes:** Task 1 functions, Task 2 exit codes.

**Produces:**
- `choose(books: list[Book], abs_items, state: dict, now: float) -> tuple[Book | None, list[tuple[Book, str]]]` (next to convert, newly held). `Book(id, title, author, epub: str | None, mtime: float)`.
- State file `~/booksweep/state.json`: per book id `{status: done|held|failed, reason, attempts, file_mtime, reported, finished_at}`.
- `booksweep.py` (one run), `--dry-run` (prints each book's decision, writes and posts nothing), `--summary` (posts and clears the day's finished, held and failed), `--approve ID` (clears a hold and skips `check_text` for that file), `--retry ID`.

Behaviour: Calibre from `/ajax/search?num=10000` and `/ajax/books?ids=`, mapping `/library/` to `/mnt/media/ebooks/calibre-library/`; Audiobookshelf from `/api/libraries/{ABS_LIBRARY_ID}/items?limit=0` (`media.metadata.title`, `authorName`). Any API error ends the run with nothing converted. Copy the EPUB, clean it with `prep_epub.py` into `/srv/docker/ebook2audiobook/ebooks/`, destination `/mnt/media/audiobooks/bookshelf/<Author>/<Title>`, `MAX_WAIT_H=6`. Three failed attempts = `failed`. A new file mtime clears `held`/`failed`.

- [ ] **Step 1: Write failing tests** for `choose` with `check_text` patched.

```python
self.assertIsNone(choose([book], [(book.title, book.author)], {}, now)[0])          # human or George exists
self.assertIsNone(choose([book], [], {"1": {"status": "done", "file_mtime": book.mtime}}, now)[0])  # ABS not scanned yet
self.assertIsNone(choose([replace(book, mtime=now - 60)], [], {}, now)[0])          # still settling, 10 min
self.assertEqual(choose([book, replace(book, id=2)], [], {}, now)[0].id, 1)
self.assertIsNone(choose([replace(book, id=2)], [], {"1": {"status": "done", "title": book.title, "author": book.author}}, now)[0])  # duplicate entry
self.assertEqual(choose([replace(book, epub=None)], [], {}, now)[1][0][1], "no EPUB")
self.assertIsNone(choose([book], [], {"1": {"status": "failed", "attempts": 3, "file_mtime": book.mtime}}, now)[0])
```
- [ ] **Step 2:** fails. **Step 3:** implement; state is written atomically and only marked `done` after exit 0. **Step 4:** passes. **Step 5:** commit.

### Task 4: Prove it, then switch it on

**Files:** Modify `docs/ebook2audiobook.md`, `docs/discord-alerts.md` (add `#book-conversions`, ID `1584260364910985367`, webhook `BOOKS_WEBHOOK` in r9's `ebook2audiobook.env`)

- [ ] **Step 1:** `booksweep.py --dry-run` on r9 over the real library. Read every "held" and every "convert" line by hand. Tune `check_text` until wrong files are held and correct ones are not; add a test for each change.
- [ ] **Step 2:** Upload a small EPUB with the Calibre web button and confirm it appears in the dry run. If it does not, stop: the listing method has to change.
- [ ] **Step 3:** One real run; play the result in Audiobookshelf.
- [ ] **Step 4:** Install cron on r9: `*/30 * * * *` sweep under `flock`, and a daily `--summary` at 20:00, logging to `~/logs/booksweep.log`. Confirm one scheduled run in the log.
- [ ] **Step 5:** Document and commit.
