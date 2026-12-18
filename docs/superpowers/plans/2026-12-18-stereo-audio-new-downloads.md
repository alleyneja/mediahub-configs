# Stereo AAC on New Downloads Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every newly imported or upgraded movie and episode gets a stereo AAC first track within about an hour.

**Architecture:** A new `audio-batch.py new` mode reads Sonarr/Radarr import history into a small pending file and runs each
pending file through the existing `add-stereo-audio.sh`. Hourly cron on the production host.

**Tech Stack:** Python 3 stdlib, bash, ffmpeg, cron.

**Spec:** `docs/superpowers/specs/2026-12-18-stereo-audio-new-downloads-design.md`

## Global Constraints
- Length (within 0.5 s) and track count are verified before an original is replaced; a failed file keeps its original.
- A failed file is retried once, then reported to Discord.
- First run covers imports since `2026-12-12T00:00:00Z`.
- `~/audio-batch/PAUSE` stops it. Files being played wait.
- No video re-encoding. mediahub-configs is public: no secrets in commits. Every commit has a WHY section.

## Review Focus
- NAS not mounted, or Sonarr/Radarr down: the job exits without advancing the cursor, so no import is lost.
- A file upgraded at the same path after an earlier conversion: converted again (`done.tsv` is not consulted).
- A file upgraded or deleted while pending: the missing path is dropped quietly, the new one arrives through history.
- A run longer than an hour: the next cron start does nothing (`flock`).
- A multi-episode file listed twice in history: converted once.

---

### Task 1: Accept mp4 files with chapters
Cause (reproduced 2026-12-18): for mp4 output ffmpeg adds a `data` (chapter text) stream, so the count goes 2 -> 4.

**Files:** Modify `scripts/add-stereo-audio.sh`; Create `scripts/test_add_stereo_audio.py`

**Interfaces:** Produces: `add-stereo-audio.sh` honours `BACKUPS` and `LOG` environment overrides (current values as defaults).

- [ ] **Step 1: Failing test.** `test_mp4_with_chapters_is_converted`: in a temp dir build a 3 s mp4 with `ffmpeg -f lavfi`
  (testsrc + sine, `-c:a ac3`) and two chapters from an ffmetadata file; run the script with `BACKUPS` and `LOG` in the temp
  dir; assert the first audio stream is `aac,2`, audio stream count is 2, and `ffprobe -show_chapters` still lists 2.
- [ ] **Step 2:** `python3 -m unittest scripts/test_add_stereo_audio.py` fails (file unchanged, `FAIL check` in log).
- [ ] **Step 3:** Make `n1`/`n2` count only video, audio and subtitle streams (exclude `codec_type=data`); add the two overrides.
- [ ] **Step 4:** Test passes.
- [ ] **Step 5:** Commit.

### Task 2: `audio-batch.py new`
**Files:** Modify `scripts/audio-batch.py`, `scripts/test_audio_batch.py`

**Interfaces:** Produces:
- `convert_one(item: dict) -> str`: the per-file body of today's `run()` loop; returns `"OK"`, `"SKIP <why>"` or `"FAIL <why>"`,
  and keeps the Plex re-read and *arr rescan. `item = {"app", "id", "path"}`. `run()` calls it and `note()`s the result.
- `add_imports(pending: dict, app: str, records: list) -> dict`: keyed by host path (`data.importedPath`, `/data/` ->
  `/mnt/media/`), value `{"app", "id", "tries": 0}`; `id` is `seriesId` or `movieId`.
- `settle(pending: dict, path: str, outcome: str) -> bool`: removes on OK/SKIP; on FAIL adds a try; at 2 removes it and returns True (report).
- `run_new()`: state in `~/audio-batch/new.json` = `{"since": iso, "pending": {...}}`.

- [ ] **Step 1: Failing tests.** `test_add_imports_maps_paths_and_dedupes` (two records, same `importedPath` -> one entry,
  path starts `/mnt/media/`); `test_upgrade_resets_tries` (re-adding a path sets `tries` 0);
  `test_settle` (OK removes; first FAIL keeps and returns False; second FAIL removes and returns True).
- [ ] **Step 2:** `python3 -m unittest scripts/test_audio_batch.py` fails on the missing names.
- [ ] **Step 3: Implement.** `run_new()` order: take a non-blocking lock on `~/audio-batch/new.lock` shared with `run()`;
  exit if PAUSE, `/mnt/nas` not mounted, or free space under `MIN_FREE`; record the time, query
  `history/since?date=<since>&eventType=downloadFolderImported` from both apps, and only after both answer, merge and save
  with the new `since`; then process pending, saving after each file; skip paths being played; drop paths that no longer
  exist; print a count of files whose `st_nlink > 1` before conversion. Initial `since` = `2026-12-12T00:00:00Z`.
- [ ] **Step 4:** Both test files pass.
- [ ] **Step 5:** Commit.

### Task 3: Report failures, try it, schedule it
**Files:** Modify `scripts/audio-batch.py`, `docs/superpowers/specs/2026-12-18-stereo-audio-new-downloads-design.md`; crontab

- [ ] **Step 1: Failing test** `test_failure_message`: `failure_message(paths: list) -> str` names each file's basename and
  stays under 1900 characters for 100 paths.
- [ ] **Step 2:** Implement it; post once per run when `settle` returned True, to the webhook in
  `scripts/lidarr-ytdl-audit.env` (#media-alerts, gitignored). No webhook: print the message.
- [ ] **Step 3: Trial.** Add `new --limit N` (process at most N pending files). Run `audio-batch.py new --limit 3`; expect
  three outcomes, each OK file probing `aac,2` first and Plex showing the new track.
- [ ] **Step 4: Retry the two mp4 failures** with `audio-batch.py run <both paths>` after removing their `FAIL` lines from
  `done.tsv`; expect OK.
- [ ] **Step 5: Schedule.** `25 * * * * python3 -u /home/jay/mediahub-configs/scripts/audio-batch.py new >> /home/jay/logs/audio-new.log 2>&1`
  (the lock is inside the script).
- [ ] **Step 6:** Note the switch-on date and the two-week Tautulli check in the spec; commit and push.
