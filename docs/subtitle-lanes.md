# Subtitle enforce: lanes, caps, retry memory (current state, 2026-12-10)

Supersedes the "status" and cap details in `subtitle-enforce-mode.md` / `subtitle-tv-mode.md` (those stay as the dated decision record).
Code: `scripts/subtitle-enforce.py` (+ `subtitle-replace.py`, `subtitle-replace-tv.py`); tests: `scripts/test_subtitle_lanes.py` and the other `test_subtitle_*.py`.

## Pipeline in one paragraph
Sonarr/Radarr import a video -> Bazarr downloads the best English subtitle and re-times it with ffsubsync -> the file sits next to the video and Plex
shows it (NOT yet checked) -> the gate measures it against the audio (a built-in 10 min settle wait, `SETTLE_SECONDS`, then queue time) -> a FAIL is
replaced by hunting candidates through Bazarr, re-syncing and re-measuring each; first one that passes wins, else "unresolved" and the original stays.

## Three lanes (cron, each with its OWN lock and its own flock file)
| Lane | Cron | Does | Lock | State keys it owns |
|---|---|---|---|---|
| `--lane new` | `*/15` | new MOVIES (gate, replace) | `~/subtitle-sweep/lock` | everything not listed below (movie keys, `unresolved`) |
| `--lane tv` | `3-59/15` | new-download TV episodes | `lock-tv` | `tv` |
| `--lane backlog --loop` | `7-59/15` | old library TV; passes run back to back for up to 45 min | `lock-backlog` | `backlog`, `backlog_tv` |

- `--lane all` (no flag) runs tv, then new, then backlog in one process; kept for manual use, no longer in cron.
- Each lane saves ONLY its own keys (`lane_of_key`), merging the rest from disk; `spot` is a merged list. A lane that saved whole-file would wipe the others' progress.
- Manual tools (`--spot`, `--sweep`, `--seed-unresolved`, dry runs, replace CLIs) take EVERY lane in `LANE_LOCKS`. While waiting they create
  `~/subtitle-sweep/want-lock` (helper `take_every_lane`); the backlog loop sees it and steps aside between passes. The tv and new lanes do not check it.
- Flock files must differ per lane (`/tmp/subtitle-enforce-{new,tv,backlog}.lock`) or the lanes serialize.
- `recover_if_idle(held_lanes)`: crash recovery restores the ORIGINAL subtitle, so it only runs when no other lane is mid-replacement.
- Backlog lane backs off when `/proc/pressure/io` some avg60 > 60 (NAS saturated). `PAUSE` file stops everything.

## Caps (per tick unless noted)
- New TV (tv lane): 20 measured, 6 replaced, **60 replaced per day**, 25 min budget (were 6 / 2 / 12 until 2026-12-09).
- Backlog TV: 40 measured, `BL_PASS_REPLACE`, 10 min budget per pass (trial values in the code).
- Movies (new lane): `CAP = 5` titles per tick; a hopeless movie costs ~9 candidates (~15-20 min on a quiet NAS).
- KNOWN BEHAVIOUR: in `tv_core` reaching the DAILY cap `break`s, so the lane stops measuring too until midnight. Candidate fix: keep measuring and park FAILs as
  "waiting for room". Not built; the cap bound on 2026-12-10 (see below).

## Retry memory (2026-12-09/10)
A failed search used to be retried forever: the restore changes the file's mtime, which was part of the "handled" key. Now `content_key(path)` = path + sha1 of the
CONTENT; an "unresolved" result is remembered 30 days (`UNRESOLVED_COOLDOWN_DAYS`) in `state["unresolved"]` (movies) / `tvs["unresolved"]` (TV). A new subtitle
file (different hash) is tried at once; `--test-title` bypasses the memory. `--seed-unresolved` (one-off, run 2026-12-10: 155 added, 181 total) filled it
from the ledger. Ledger `ts` for enforce rows is local-time TEXT, not a number.

## Measured facts behind these choices (Dec 2026)
- ~340 h of replacement work in the logs: 61% bought nothing. Unresolved movies cost 152 h (404 attempts on 175 titles, one title 8 times).
- New content ~54 episodes/day, ~3 movies/day. Candidate try: 1.4-1.9 min quiet NAS, 3.9+ min while the NAS was saturated by downloads.
- Before the tv lane, new TV waited a median ~61 h (1,231 files queued): short TV step, then up to an hour of movies, plus the old 12/day cap.

## First full day with the tv lane (checked 2026-12-10 18:00)
- Why recorded: the tv lane is much slower than first guessed (~80/h); do not size changes on that guess.
- New-TV queue 1,227 (early morning) -> 1,083; median age of waiting files 72 h (was ~61 h); 91 are under a day old.
- tv lane 06:33-17:55: 206 measured (~18/h), 141 FAIL. Of those 49 replaced, 92 unresolved. Three shows account for 75 of the 92.
- The 60/day cap counts successful replacements only. It was reached at 17:55, so the lane stops measuring until midnight.
- Backlog TV: 9,547 (06:01) -> ~9,430 still to look at; 28 replaced today. No tracebacks in any lane log.

## Bazarr subtitle upgrades are OFF on purpose (2026-12-11). Do not turn back on without fixing the below.
- Why: Bazarr's weekly upgrade (Mondays ~18:00, last 7 days of downloads, manual ones included) ranks by metadata, not timing. It overwrote 430
  gate-replaced subtitles (337 episodes, 93 movies) on 11-23, 11-30 and 12-07 with unchecked files.
- Set: `upgrade_subs: false` in Bazarr (was true), via `POST /api/system/settings` `settings-general-upgrade_subs=false`. Revert with `=true`.
- Verify: `docker exec bazarr grep upgrade_subs /config/config/config.yaml`. The scheduled job still lists, but finds nothing when off.
- Still open: re-check the overwritten ones; the gate's Bazarr blacklist rows hold UUID tokens, not provider ids, so rejected subs can return.

## Deploying changes safely
A running tick keeps the OLD code until it exits (movie ticks can run an hour). Before deploying, comment out the lane cron lines (or check `ps` for a tick that
started before the deploy and wait for it), because old code runs TV itself and saves non-backlog keys. Run every suite in the repo after copying.

## Open decisions (Jay)
- Spot-check rate: every 5th replacement is flagged (~20/day at the higher volume). Unchanged, unanswered.
- Daily TV cap / waiting list (above). Stop hunting for shows where nothing ever passes (proposed 2026-12-10). Possible shorter budget for hopeless movies. Optional lane for movies' backlog is not needed (movie backlog finished 2026-12-08).
