# Stereo AAC on new downloads: design (live since 2026-12-19)

## Why
Jay wants every library file to play on any device (#97). Plex history showed Roku and Fire TV clients most often make
Plex convert the sound. The December batch fixed the backlog (1,468 files); files downloaded since get nothing.

## Goals
- Every newly imported or upgraded movie and episode gets a stereo AAC first track, without anyone asking.
- Same safety checks as the batch: length and track count verified before the original is replaced.

## Non-goals
- Video re-encoding (#104). Converting the never-played backlog. Choosing languages: the new track is made from the
  default track and every original track stays.

## Approaches
| | Gains | Costs |
|---|---|---|
| **A. Hourly job on the production host (recommended)** | Reuses `audio-batch.py` and `add-stereo-audio.sh`; skips files being played; catches up after a reboot | Up to an hour's delay |
| B. Sonarr/Radarr on-import script | Immediate | The script runs inside the *arr containers, which would need ffmpeg and a queue of their own |
| C. Tdarr step | One tool for audio and compression | Needs the library mounted in Tdarr, which is not approved; ties this to #104 |

## Design (A)
- A new `audio-batch.py new` mode asks Sonarr and Radarr for files imported since the last run and runs each through the
  existing conversion. Cron, hourly, with `flock`.
- Start point: the day it is switched on, plus a one-time pass over files imported since the batch list was built
  (2026-12-12).
- A failed file is retried once, then reported to Discord. The original stays.
- A file hardlinked to a seeding torrent is safe to seed (the replacement is a new file) but then takes its space twice
  until the torrent is removed. The job reports how many there were.
  Measured 2026-12-18: 25 of 2,657 imports in the previous 30 days came from torrents (6 GB). The batch itself left no
  second copies (no file in `downloads/` matches the original size of any converted file).
- `PAUSE` file stops it, as with the batch.

## Fit with compression (#104)
The two complement each other. The Tdarr pilot settings copy all audio untouched (`-map 0 -c copy`), so an added AAC
track survives compression. Both rewrite whole files, so they must not work on the same file at once: before any
compression run, make both respect one shared lock or "in progress" list. The converter already refuses to replace a
file that changed while it was working. After compression, check on a few files that the AAC track is still first and
default.

## Check it is worth it
Switched on 2026-12-19; check due 2027-01-02. Two weeks after switch-on, compare Tautulli audio conversions before and after. If they have not dropped, turn it off.

## Left to the builder
How "imported since last run" is stored, and log wording.
