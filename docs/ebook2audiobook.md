# ebook2audiobook (epub → audiobook with local TTS)

`stacks/ebook2audiobook-r9` runs [DrewThomasson/ebook2audiobook](https://github.com/DrewThomasson/ebook2audiobook)
(e2a) on mediahub-r9's RTX 5070 Ti. It is for books we own as epub but can't find as an
audiobook (first one: Marty Klein, *Sexual Intelligence*, Dec 2026).

- **Web UI:** `http://100.121.244.45:7860` (r9's Tailscale address only, because Gradio has no login).
  Upload an epub, press Convert, then download the m4b. Defaults: Kokoro, CUDA, voice Eric.
- **Headless:** `docker compose run --rm -T ebook2audiobook --headless --ebook /app/ebooks/<file> --language eng`.
- **Queued until the GPU is free, then into Audiobookshelf + #media-alerts:**
  `systemd-run --user --unit e2a-<label> --collect scripts/run_when_gpu_free.sh <label> /app/ebooks/<file> "/mnt/media/audiobooks/bookshelf/<Author>/<Title>"`
- **Clean the epub first:** `python3 -I scripts/prep_epub.py in.epub out.epub [--drop REGEX] [--list]`.
  It drops the cover, contents, praise, credits, copyright and footnote pages, and spells out decades.
  Run `--list` first to see what it would drop. Then put the output in `/srv/docker/ebook2audiobook/ebooks/`.

Audiobookshelf's folder watcher has not reacted to new folders since about Nov 17, 2026, so
run_when_gpu_free.sh requests a library scan through the API afterwards. Key: Audiobookshelf API key
"homelab-automation" (Settings > API Keys), stored in gitignored `stacks/ebook2audiobook-r9/ebook2audiobook.env`
on r9 and `scripts/audiobookshelf.env` on production. r9 trusts production's Caddy CA through
`/srv/docker/ebook2audiobook/production-caddy-root.crt`.

## Engine choice: Kokoro-82M, not XTTSv2 (bake-off 2026-12-03)

Same app, same input (the book's 1,582-word Introduction), on r9 while the lyrics re-timer was also
using the GPU. Measured with `scripts/bench.sh`. Accuracy was measured with
`scripts/score_tts.py`, which transcribes the output with SubGen's Whisper and compares it to the book
text. Raw WER includes Whisper's own number formatting, so the errors unique to each engine are the
real signal.

| | Kokoro (q8 GGUF, audio.cpp) | XTTSv2 |
|---|---|---|
| Introduction (≈11–12 min of audio) | 39 s | 135 s |
| Full book, 7.4 h of audio | **14.1 min (31× real time)** | ≈70 min (estimated) |
| WER, raw | 2.5 % | 2.7 % / 3.0 % (two runs) |
| Errors unique to the engine | ≈2 | 7–9 per run, different each run: invented phrases ("more answer an eye and beware"), stutters, stray words at sentence ends |
| Peak VRAM | 2.3–2.7 GB | 2.6 GB |
| RAM | 2.5–3.7 GB | 5 GB |
| Model download | 82 MB | ≈2 GB |
| Blind listening (Jay) | "way more human" | "100% robo" |

Kokoro on CPU (`--device CPU`) is a usable fallback: 4.4× real time, using about 10 of 24 threads.
Image: 24 GB on disk. e2a uses no VRAM while idle.

Voice: since 2026-12-21 `am_eric` (American male), picked from a 28-voice sample reel (it was `bm_george`, British male, before; books converted by then keep George's voice). Make a new reel with
`scripts/kokoro_voice_samples.py`. To change the voice, edit `KOKORO_VOICE_ENG` / `KOKORO_LANG_ENG` in
the compose file (British `b*` voices use `en-gb`, American `a*` voices use `en-us`) and run `up -d`.

## Things that look wrong but are deliberate

- **`scripts/start.sh` is the entrypoint.** e2a has no setting for its defaults. The UI and CLI default
  to CPU and XTTS, and Kokoro's English voice is hardcoded to `af_heart`. start.sh edits those lines on
  every start and **refuses to start if an edit doesn't apply**, so an upstream change can't silently
  bring back CPU/XTTS. Upstream's voice dropdown is for cloning: with Kokoro, choosing a file there
  runs voice conversion on top of the default voice. Leave it empty.
- **Image tag `cu132`** matches the driver's CUDA 13.2. The 5070 Ti is Blackwell (sm_120). Never use a
  tag older than the driver's CUDA version.
- **prep_epub.py removes dropped pages from the manifest, not only the spine.** e2a reads every manifest
  document and puts any that aren't in the spine at random places in the chapter order. (Seen
  2026-12-03: a spine-only trim gave a 33-chapter book in scrambled order.)

## Known upstream problems (v26.12.1)

- "1960s" is read as "one thousand, nine hundred and sixtys" (`year2words()` only matches bare
  4-digit years). prep_epub.py fixes it; books uploaded straight into the UI still have it.
- Image-only pages (covers) are run through OCR and read out as gibberish. prep_epub.py drops them.
- Some chapter titles keep a leftover `[break]` tag.
- No VRAM wait or retry: if the GPU is full it fails with CUDA OOM at model load (exit 1). On
  2026-12-03 the lyrics re-timer held 10 of 16 GB for 11 h. Use run_when_gpu_free.sh for big books.

## The sweep: every Calibre EPUB gets an audiobook

`scripts/booksweep.py` runs from r9's crontab every 30 minutes under `flock` and converts at most one
missing book per run. `--dry-run` shows what it would do. A daily `--summary` posts to Discord
`#book-conversions`; problems post as they happen.

- **Held** books are not converted: no EPUB, or the contents do not look like the labelled book
  (title page, author, English, length). If the file is fine, `booksweep.py --approve <calibre id>`.
- **Failed** after three tries: see `~/logs/booksweep.log`, then `--retry <calibre id>`.
- State is in `~/booksweep/state.json` on r9. Replacing a book's file clears a hold or failure.
- Our copies go to `<Author>/<Title> (Eric)` (`(George)` before 2026-12-21; both count as "has an audiobook"). **Keep the suffix**: without it they share a
  folder with a human narration and Audiobookshelf merges the two.
- It reads a **copy** of `metadata.db`. Do not point it at the live file (no mmap on the pool), and do
  not switch to the content server, which may not see books uploaded through the Calibre web page.

## Chapter markers: `scripts/audiobook_chapterfix.py` (production, added 2026-12-21)

ebook2audiobook makes one chapter per file inside the epub and titles it from that file's first line
of text. Many ebooks keep a tiny "heading" file in front of each chapter, so a finished `.m4b` had 20-40
chapters for a book with half that, a 2-second "Chapter 1 - The Boy Who Lived" marker ahead of the real
chapter, and titles like `T HE F OUR A GREEMENTS; [break]Wisdom Book...`. The audio was always fine.
The chapter times are right by construction (they come from our own audio, not from an Audible listing),
so nothing "drifts" when a book is longer or shorter than a human narration. Only the list was untidy.
The voice model is not involved.

`audiobook_chapterfix.py` rewrites only the chapter list (`ffmpeg -c copy`; audio md5 and duration must
match before the file is swapped in), then updates Audiobookshelf through its API. Rules: chapters under 15 s merge
into the one after them; titles are cut at `;` / `[break]` and tidied; a heading that is really a
sentence becomes `Section N: first words...`; leading tiny chapters become "Opening".

- **Cron (production):** `*/30 * * * * flock -n /tmp/chapterfix.lock python3 -I ~/mediahub-configs/scripts/audiobook_chapterfix.py --apply >> ~/logs/audiobook-chapterfix.log 2>&1`
  It also fixes new books: r9's conversion copies the file and asks ABS to scan, and this follows up
  within 30 minutes.
- **Only touches files with a chapter title containing `[break]`** (what ebook2audiobook leaves).
  Human-read files never have it, and a fixed file has none left, so reruns are no-ops. Do not widen
  that test to "any book with tiny chapters".
- **Undo:** the old chapter list of every fixed book is in `~/audiobook-chapter-fix/`; restore with
  `audiobook_chapterfix.py --restore '<Author>/<Title>/<file>.m4b'`. Dry run = no `--apply`.
- **ABS keeps the chapter list it first stored** and ignores changed chapters inside the file (a library
  scan says "up to date"). That is why the script posts the new chapters to `/api/items/<id>/chapters`.
- **Limits:** it cannot invent structure. Beloved's epub has no chapter files, so it stays 5 big chapters;
  fixing that needs `prep_epub.py` to split on headings inside the text. Epubs with garbled OCR (How to
  Win Friends) get tidier but not good titles.

## Splitting omnibus/trilogy epubs: scripts/epub_split.py

- **Why:** a bundle (e.g. Fifty Shades trilogy, Sleeping Beauty trilogy) fails booksweep's single-title check and would become a 25-50 hour audiobook. Each book is better as its own Calibre entry.
- **How:** `python3 -I scripts/epub_split.py <unzipped epub dir> <opf path inside it> <out.epub> "<title>" "<author>" <first spine index> <last spine index> [--skip i,j]`. It copies the chosen spine items unchanged and rebuilds only the OPF and TOC, drops unreferenced images and skips in-book contents pages you name. Find the boundaries by listing the spine (title/copyright pages mark each book's start).
- **Then:** `calibredb add -d -t ... -a ... -s <series> -S <n> -l eng` for each part, `calibredb remove` the bundle, and keep the original epub somewhere (Dec 2026: `~/ebook-split-backup/`). Check the word counts add up to the bundle's and each part ends where the story ends.
- **Limits:** needs clean per-book boundaries. Covers must be added by hand if the bundle only has one.
