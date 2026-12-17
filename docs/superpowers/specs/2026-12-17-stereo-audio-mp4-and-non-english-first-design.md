# Stereo audio job: cover MP4 files and non-English-first files (short design)

Status: approved by Jay 2026-12-17. Parent: mediahub-issues #97 (stereo AAC track for direct play).

## Intent and why
The first run (950 converted, 709 skipped on purpose, 2 failed) skipped 296 MP4s and 222 files whose first audio track is
not English. Jay wants those covered too, with two rules: every audio language that is there now stays, and the default
stays whatever it was before the job touched the file. Goal is the same as #97: every file has a stereo AAC track so any
player can direct-play the sound.

## Goals / non-goals / anti-goals
- Goals: stereo AAC added to the 296 MP4s (210 Friends, 75 Outlander, 11 movies) and the 222 non-English-first files
  (119 Japanese, 72 German, 19 French, a few others; 208 TV, 14 movies).
- Non-goals: changing default language, removing tracks, converting MP4 to MKV, re-encoding video.
- Anti-goals: any file that loses a language, switches default language, changes name or extension, or is overwritten
  after an *arr upgrade replaced it during conversion.

## Constraints
- MP4 files are mostly one 5.1 AAC track and no embedded subtitles (24-file sample). MP4 keeps its container: converting
  to MKV would rename files and make Sonarr and Plex re-read them.
- Existing safety stays: original kept until checks pass, same duration (within 0.5 s), exactly one more stream, source
  unchanged during conversion, one file at a time at low priority, PAUSE file, Plex and *arr re-read afterwards.
- r9 is off the UPS; this runs on i7 (production), same as the first run.

## Approaches considered
1. Extend audio-batch.py / add-stereo-audio.sh (chosen): reuses the verified routine.
2. Remux MP4 to MKV first: rejected (renames, Sonarr/Plex churn).
3. Leave MP4 and foreign-first files alone: rejected by Jay.

## Design
- Stereo track is made from the track that is default now (the first track when none is flagged). It carries that
  track's language tag, becomes the first and default track, and all original tracks follow unchanged. So the default
  language does not change and no language is lost. The two "default is not first" files use the same rule.
- MP4: same ffmpeg copy with `-f mp4`; the new track is added in place, name and extension unchanged.
- skip_reason() stops skipping "not an mkv" and "first track is X although English exists"; it still skips already
  stereo AAC first, no audio, and any file that fails a pre-check.
- Trial first: one Friends MP4, one Japanese-first anime episode, one German-first file; check by ffprobe (tracks, languages,
  default flag, duration) and Plex before the full list (~518) runs as the same reboot-proof user service.

## Left to the builder (my calls)
Track title and mix settings (same as the first run); run order (anime and Friends first); the exact list-file name.
