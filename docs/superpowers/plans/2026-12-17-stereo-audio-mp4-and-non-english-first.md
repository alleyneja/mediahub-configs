# Stereo audio for MP4 and non-English-first files: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (small, tightly coupled change; done inline).

**Goal:** Add the stereo AAC track to the 296 MP4s and 222 non-English-first files the first run skipped, keeping every language and the old default.
**Architecture:** `audio-batch.py` decides what to convert and which track to derive from; `add-stereo-audio.sh` does the ffmpeg work and checks. The python passes the source track index to the script in env `SRC_TRACK`.
**Tech Stack:** python3 unittest, bash, ffmpeg/ffprobe.
**Spec:** `docs/superpowers/specs/2026-12-17-stereo-audio-mp4-and-non-english-first-design.md`

## Global Constraints
- Same checks as run 1: duration within 0.5 s, exactly one more stream, original kept until checks pass, source unchanged during conversion, one file at a time, nice 19 / ionice idle, `~/audio-batch/PAUSE` stops it.
- MP4 stays MP4 (same name, same extension). No video re-encode. No track removed.
- New track: AAC 192k stereo, title "Stereo AAC (compatible)", language copied from its source track, first and default; every other audio track not default.

## Review Focus
- Default track is not first (2 files): stereo comes from the default track, old tracks follow.
- Several audio tracks flagged default: only the new track ends up default.
- MP4 with an attachment or non-mov_text subtitle stream: fails cleanly and leaves the original, never a half file.
- Skipped lines from run 1 must be retried; OK and FAIL lines must not be.

### Task 1: What gets converted (audio-batch.py)
**Files:** Modify `scripts/audio-batch.py`; Test `scripts/test_audio_batch.py`
**Interfaces:** Produces `source_track(streams) -> int` (index among audio streams of the default track, else 0); `skip_reason` no longer returns the "English"/"default" reasons.
- [ ] Update tests: `test_never_changes_which_language_plays` becomes `test_foreign_first_and_non_first_default_are_converted` (both cases return None); add `test_source_track_is_the_default_one` (default on index 1 -> 1; no default -> 0).
- [ ] Run; expect FAIL. Implement; run; expect PASS.
- [ ] In `run()`: accept `.mkv` and `.mp4`; `finished` ignores run-1 SKIP lines ("not an mkv", "first track is", "the default track is not"); `run PATH...` restricts the todo list to those paths (trial); export `SRC_TRACK` to the script.

### Task 2: The ffmpeg step (add-stereo-audio.sh)
**Files:** Modify `scripts/add-stereo-audio.sh`
- [ ] Source track from `${SRC_TRACK:-0}`; channels read from that track; container flag `-f mp4` for `.mp4`, `-f matroska` otherwise; skip `-map 0:t?` for mp4.
- [ ] Map: new track from `0:a:$SRC`, then all originals; clear default on every output audio track after the first (loop to n).
- [ ] Verify on the trial files with ffprobe (see Task 3).

### Task 3: Trial, then full run
- [ ] Trial on one Friends MP4, one Japanese-first anime episode, one German-first file: ffprobe shows N+1 audio tracks, new one first/default with the right language, originals' languages unchanged, duration within 0.5 s, original removed only after OK, Plex plays/direct-plays.
- [ ] Jay looks at the result before the full list runs (user service `audio-batch.service`, same as run 1).
- [ ] Commit each task with a WHY section.
