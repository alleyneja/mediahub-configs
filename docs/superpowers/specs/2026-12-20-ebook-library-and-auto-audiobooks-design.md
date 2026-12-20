# Bigger ebook library + automatic audiobooks

Date: 2026-12-20. Status: approved 2026-12-20.

## Why

The Calibre library is small (about 90 entries), so there is little to discover. Growing it
widely, with an audiobook for every book, gives more chances to find one that grips. Some
misses are expected and fine: the aim is to learn what works, not to pick only hits.

## Done when

1. 175 new books are requested in bookshelf-ebooks. Each is either in Calibre and passes the
   text check below, or is on a "not found / wrong file" list.
2. Every Calibre book with an EPUB has an audiobook in Audiobookshelf (human or George), or
   is on a "held / failed" list with the reason.
3. A book added later gets a George audiobook with no manual step.

Part 1 can finish before part 2: conversion is estimated at about 50 GPU-hours.

## Part 1: the books

| Shelf | Books |
|---|---|
| Thrillers, sci-fi, mystery | 45 |
| Journeys and myth | 30 |
| Fantasy | 25 |
| True stories that read like novels | 25 |
| Literary and classics | 25 |
| Ideas and growth | 25 |

- Claude picks the titles; no title-by-title approval. Some weight goes to short books with
  something underneath. Goodreads-style ratings from Bookshelf are a quality check, not the
  picker.
- No book already in Calibre. English EPUBs. First book of a series only.
- Request single books. **Do not monitor whole authors**, or Bookshelf will fetch their
  back catalogue.
- Ten are marked as "start here".
- After the first round of searching, the books that could not be found are given to the owner,
  who may have copies. Those are added with the Calibre web Upload button and the sweep treats
  them like any other book.
- The list and reading preferences are kept out of this repo, which is public.

## Part 2: the sweep

Runs on mediahub-r9 about every 30 minutes, one conversion at a time:

1. Find Calibre books with no audiobook in Audiobookshelf.
2. **Human narrator already there:** skip.
3. **Text check:** the EPUB's inside (metadata, opening pages, length) must match the Calibre
   title and author. A mismatch is held and reported, not converted.
4. Wait for a free GPU, clean with `prep_epub.py`, convert with Kokoro `bm_george`, copy into
   the Audiobookshelf library, trigger a scan.
5. **Failures:** retry a limited number of times, then stop and report.

Discord: its own `#book-conversions` channel, so these stay out of the media alerts channel.
Problems are posted when they happen, plus one daily summary of what finished (not one message
per book).

Reuse `run_when_gpu_free.sh`, `prep_epub.py` and the existing George setup.

## Constraints

- Never open `metadata.db` through `/mnt/media` (see `docs/calibre-library-on-ext4.md`). The
  sweep only reads the library.
- The GPU is shared; streaming and other GPU jobs come first.
- Bookshelf can overwrite an existing book's file when a download looks like it, so back up the
  Calibre library before the bulk request.

## Approaches considered

- **Regular sweep (chosen):** catches books however they arrive, covers existing ones, retries
  after failures or a power cut. A new book may wait 30 minutes.
- **Trigger on Bookshelf import:** immediate, but misses manual uploads and existing books, and
  a missed trigger is lost.

## Not doing

Web page or dashboard, priority queue, other voices, PDF conversion (reported as held),
Kindle delivery changes, fetching human audiobooks, replacing a George copy if a human one
turns up later.

## Known limits

- The text check catches a wrong book, but may miss an abridgement, a different translation or
  a sample chapter of the next book at the end.

## Left to the builder

How to list Calibre books, how to match titles between Calibre and Audiobookshelf, state
storage, retry count, and match thresholds. The matching must err towards reporting.
