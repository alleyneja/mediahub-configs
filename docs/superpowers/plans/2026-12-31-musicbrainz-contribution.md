# MusicBrainz Contribution Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Turn an album we have into a pre-filled MusicBrainz "Add release" page the owner reviews and submits, then track it in Lidarr.

**Architecture:** One script, `scripts/mb_seed.py`, with subcommands around a reviewable `album.json`. It never submits anything.

**Tech Stack:** Python 3 stdlib, `unittest`, `ffprobe`.

**Spec:** docs/superpowers/specs/2026-12-31-musicbrainz-contribution-design.md

## Global Constraints
- No auto-submit: the generated page needs a click, and MB's own "Enter edit" is the owner's.
- No MB credentials anywhere.
- MB API: at most 1 request/s, User-Agent `mediahub-mb-seed/0.1 (https://github.com/alleyneja/mediahub-configs)`.
- A failed or busy search is "unknown", never "not found".
- Every release has `sources`; unknown fields are omitted, never guessed.
- The edit note says Claude (AI) prepared the entry and the submitter reviewed it.
- The repo is public: no personal data or keys.

## Review Focus
- Titles with quotes, `&`, `<`, accents: arrive in MB unchanged (Task 1).
- MB busy, HTTP 503 or an `error` body: reported as unknown (Task 2).
- Combined artist tags ("A, B, C"): flagged for a person to split, never split automatically (Task 1).
- Files out of order (10 before 2): ordered by track tag (Task 1).
- Release already in MB: `page` refuses to run without a clean `check` or `--force` (Task 2).

## album.json
`title`, `artist_credits` [{`name`, `mbid`?, `join`?}], `types` [str], `status`, `year`, `country`?, `label`?, `barcode`?,
`sources` [url], `tracks` [{`title`, `length_ms`, `artist_credits`}].
Various Artists mbid: `89ad4ac3-39f7-470e-963a-56509c546377`.

### Task 1: Draft and page
**Files:** Create `scripts/mb_seed.py`, `scripts/test_mb_seed.py`

**Interfaces (produces):** `draft(folder: Path) -> dict`; `seed_fields(album: dict) -> list[tuple[str, str]]`; `render_page(fields: list, title: str) -> str`.
CLI: `draft FOLDER -o album.json`, `page album.json -o page.html`.

- [ ] **Step 1:** Write failing tests:
  - `test_seed_fields`: contains `("name", title)`, two `type` entries for `["album","compilation"]`, `("events.0.date.year","2010")`, `("mediums.0.track.0.name", …)`, `("mediums.0.track.0.length","301567")`, `("mediums.0.track.0.artist_credit.names.0.name", …)`; no `barcode` key when absent.
  - `test_edit_note`: `edit_note` contains every source URL and "Claude".
  - `test_no_sources_rejected`: `seed_fields` raises `ValueError`.
  - `test_escaping`: a title `A "B" & <C> é` round-trips through `html.parser` from `render_page`.
  - `test_no_autosubmit`: page has `action="https://musicbrainz.org/release/add"`, `method="post"`, `enctype="multipart/form-data"`, `accept-charset="utf-8"`, a submit button, no `<script`.
  - `test_draft_order_and_flags`: with ffprobe stubbed, tracks sort by numeric track tag; an artist containing "," is listed in `needs_review`.
  - `test_needs_review_blocks_page`: non-empty `needs_review` makes `seed_fields` raise `ValueError`.
- [ ] **Step 2:** `python3 -m unittest scripts/test_mb_seed.py` fails.
- [ ] **Step 3:** Implement. Field names as in https://musicbrainz.org/doc/Development/Seeding/Release_Editor.
- [ ] **Step 4:** Same command passes. Commit.

### Task 2: Duplicate check and status
**Files:** Modify `scripts/mb_seed.py`, `scripts/test_mb_seed.py`

**Interfaces (produces):** `mb_search(entity: str, query: str) -> list | None` (None = unknown); `check(album: dict) -> str` returning `"clear"`, `"possible-duplicate"` or `"unknown"`.
CLI: `check album.json` (stores the result and a hash of the album in `album.json`), `status RELEASE_MBID`.

- [ ] **Step 1:** Write failing tests, HTTP stubbed: 503 and `{"error": …}` give `unknown` after 3 tries; a matching release group gives `possible-duplicate`; empty results give `clear`; calls are spaced at least 1 s; `page` exits non-zero unless the stored result is `clear` for the unchanged album, or `--force`.
- [ ] **Step 2:** Tests fail.
- [ ] **Step 3:** Implement. Search artists, release groups and releases. `status` prints whether MB has the release and whether Lidarr's `album/lookup?term=lidarr:<release-group-mbid>` returns it (key read from the `lidarr` container, never printed).
- [ ] **Step 4:** Tests pass. Commit.

### Task 3: Runbook and Parang Lime
**Files:** Create `docs/musicbrainz-contribution.md`; modify `docs/music-not-in-musicbrainz.md` (link to it)

- [ ] **Step 1:** Write the runbook: draft, research and fill, check, page, owner submits, status, add the album in Lidarr under its artist, manual import of the existing files.
- [ ] **Step 2:** Draft Parang Lime from `/mnt/media/music/Various Artists/Parang Lime - Latin Folk Music from Trinidad (2010)`; verify tracks and credits against a source; run `check` and `page`.
- [ ] **Step 3:** Send the page to the owner. Verify with them that MB shows the fields filled in; fix what did not arrive. Commit, push, comment on mediahub-issues #107.
