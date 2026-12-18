# Tdarr pilot on r9 (mediahub-issues#97) — started 2026-12-16

**Goal (Jay, 2026-12-16):** "get us the shows, but keep the bloat down on our storage." Re-encode x264 files to HEVC on
r9's RTX 5070 Ti so the library grows more slowly. Not a format-standardising project; the earlier compatibility idea in #97
is still open and unapproved.

## What is deployed

- `stacks/tdarr-r9` on r9, image pinned 3.13.00. UI at `http://100.121.244.45:8265` (tailnet only). Login: user `admin`,
  password in `/srv/docker/tdarr/tdarr.env` on r9 (not in git).
- Only mount: `/mnt/media/downloads/tdarr-pilot` (copies of 4 episodes). **The real library is not mounted.** Do not mount it
  without Jay's written approval: Tdarr replaces files in place.
- Library `Pilot x264 to HEVC`: basic mode, ffmpeg, only `h264` video transcoded, output to `/pilot/out`, processing now OFF.
  Args: `-map 0 -c copy -c:v hevc_nvenc -preset p5 -rc vbr -cq 25 -b:v 0 -pix_fmt yuv420p` (8-bit on purpose: the projector
  struggled with 10-bit HEVC, see #97). Audio and subtitles are copied untouched.
- Results wait in Tdarr's "staged" list until approved (`tdarr-cli staged approve`). Keep it that way for any real run.
- CLI wrapper used from i7: `ssh r9`, then `docker exec -e TDARR_API_KEY=... tdarr tdarr-cli ...`.

## Pilot results (4 files, 10.8 GB in, 6.4 GB out, -41%)

| File | Before | After | Saved |
|---|---|---|---|
| 24 Hours S01E01 (3.9 GB/65 min) | 3,640 MB | 1,667 MB | 54% |
| 24 Hours S03E01 | 3,489 MB | 1,468 MB | 58% |
| Crime in Progress S01E07 | 1,622 MB | 1,446 MB | 11% |
| Crime in Progress S01E04 | 1,523 MB | 1,510 MB | 1% |

Length identical to the frame. PSNR vs original on a 60 s sample 46.8-49.6 dB. Audio/subs unchanged.

**What this means:** savings depend on the source bitrate. Big 1080p WEB-DLs (about 3+ GB per episode) halve; files that are
already around 1.5 GB per 42 minutes barely change. The library already holds about 7,800 x265 files; re-encoding those saves
nothing. A real run should only pick x264 files above roughly 5 Mbps and skip the rest.

## Not done yet

- Projector playback of an HEVC 8-bit result (not tested).
- Any real-library run. Needs: Jay's approval, r9 back on the UPS with `gpu-clock-cap.service` enabled (#100), a rule that
  skips low-bitrate and x265/AV1 files, and the Plex stale-file refresh after each replace
  (`gotcha_plex_stale_media_after_arr_replace`). Sonarr also needs a rescan of replaced files.
- Jay (2026-12-18): a compression run must not conflict with the stereo audio job. Both rewrite whole files; see
  `docs/superpowers/specs/2026-12-18-stereo-audio-new-downloads-design.md`.
- The telenovela cleaning job (#96) was still running on r9 during the pilot and shares the GPU.

## Projector test (2026-12-16)

A temporary Plex library on r9 pointed at the four re-encoded copies. Jay checked picture and sound, and the projector
(Fire TV) direct-played the 24 Hours S03E01 HEVC + EAC3 file with no transcode, confirmed on the server. The library was
removed afterwards (Plex entry only). The four copies still sit in `tdarr-pilot/out`. No wider run is approved.
