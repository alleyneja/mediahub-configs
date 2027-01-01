# lidarr-downloader length-check patch (#80)

`processing.py` replaces the image's `/app/processing.py` (bind mount, read-only).
`processing.py.orig` is the unmodified file from the pinned image digest
(sha256 4028099cf537ac9f6280ce8c872f5df118bee1ecab9fcdb7f0a6484f71af8e75);
`processing.py.diff` is the change, suitable for an upstream PR.

**What it does:** after each YouTube download, measure the real file. If it is
shorter than the MusicBrainz length, or shorter than the length the source was
listed at, by more than `duration_tolerance` (10s), the candidate is rejected and
its URL banned, and the existing candidate loop moves on to the next one (album
playlist track -> fresh YouTube search). Longer files are left alone (alternate
editions; AcoustID and the audit cover wrong songs).

**Why:** search results and the official-playlist fast path only carry a *listed*
length. Jodeci "Get On Up" was listed at 249s but the stream served was 200s, and
nothing measured it until the audit did.

**On an image bump:** `diff processing.py.orig <new /app/processing.py>`; if
unchanged, keep the patch, otherwise re-apply `processing.py.diff` by hand.
**Rollback:** delete the `./patches/processing.py` volume line and `docker compose up -d`.

**YouTube bot-wall circuit breaker:** if 5 downloads in a row fail with "Sign in to
confirm you're not a bot" (a success resets the count; other errors neither count
nor reset), the downloader sets `queue_paused`, stops the active job (which also
clears the queue) and posts "YouTube bot check: downloads paused" to #media-alerts
(`album_error`). Resume by hand with `POST /api/download/queue/pause` once the block
lifts (Oct 17's took ~6h). Motivation: the scheduler would otherwise keep retrying
through a block, probably prolonging it.

**Live-stream guard (Oct 19):** before each download, `_is_live_stream()` does a
metadata-only yt-dlp lookup (`process=False`, ~1-2s) and rejects the candidate
(outcome "live stream", URL banned) if `live_status` is `is_live`/`is_upcoming`.
Why: "24/7 lofi radio" streams match generic track titles ("Sad Lofi"); the length
check only runs *after* a download finishes, and a live stream never does, so
ffmpeg recorded one for 40+ min and wedged the whole album job. Note
`is_live` is None under `process=False`; only `live_status` is reliable. The check
fails open (any lookup error -> normal download).

**One pass first (Oct 23, `scheduler.py`):** upstream's scheduler only skips albums
attempted within `scheduler_retry_after_hours`, so a partly-failed album re-entered the
pool after 72h alongside untouched ones (Chillhop lofi albums with no YouTube source
kept taking slots, ~1h each). The patch queues only albums with no history at all
(`get_attempted_album_ids_since(0)`: download_logs or track_downloads) while any exist;
retries resume once every missing album has had a first attempt. Clearing history makes
those albums count as never-attempted again. A per-album retry cap is a possible follow-up.
Diff: `scheduler.py.diff`; original: `scheduler.py.orig`.

**Unverified-keep report (Oct 25, `processing.py`):** every track accepted without AcoustID
confirmation (the no-verify branch and the unverified-fallback keep) is recorded with its
YouTube channel via `_note_unverified_keep`; `_uploader_trusted` marks it trusted when it
came from the official album playlist, a YT Music hit, or the artist's own/Topic channel.
`_verify_summary_lines` adds e.g. "17 kept unverified (3 non-artist uploader: Mr. Success <-
Rory Penland)" to the album's Discord AcoustID field. Report only: nothing is rejected on
this signal yet (decide after a few days of reports). Also added to forbidden_words_custom
(app config, not the repo): "covered by", "cover by", "cover version".

**Nov 16 fixes (#80):**
- `processing.py` `_track_number`: on a multi-disc album whose `absoluteTrackNumber` repeats per disc (Ed Sheeran "5"), number by (disc, track) position. Before, two "Homeless" tracks both wrote `02 - Homeless.mp3`, the second overwrote the first and one track stayed Wanted, re-downloaded every 72h.
- `scheduler.py` retry cap: `scheduler_max_attempts` (default 3, 0 = unlimited) counts `download_started` logs per album; capped albums are skipped and announced once ("Scheduler: retry cap reached"). Queue by hand to retry.
- Audit (`scripts/lidarr-ytdl-audit.py`): MusicBrainz length 0 = unknown, never "100% off" (it deleted 74 files, Sinatra/Russ looped); track lookup uses the same numbering as the downloader.
- `processing.py` same-song last resort (Nov 16): an AcoustID recording-id mismatch whose matched title equals the expected title (score >= 0.9, artist in the upload) is held as a last resort even when MusicBrainz has no length (0 = unknown), and `_same_song` ignores a trailing "(freestyle)/(remastered)/(explicit)/(clean)/(radio edit)/(demo)…" tag. Remix/instrumental/acoustic still count as different songs. Motivation: Eminem "Despicable (freestyle)" had a 0.944 "Despicable" match rejected 4 times.
- `processing.py` (Nov 16, later): a held same-song last resort now beats an unverified candidate (previously the unverified one won, then failed min_match_score and the held file was discarded: Sinatra Bim Bam Baby/Sunflower/Lean Baby). `_same_song` also ignores a session-date tag like "(April 2, 1953)".

**Owned-title skip (Nov 17, `processing.py`, #80):** Lidarr models each edition as its own album, so an anniversary edition or a greatest-hits compilation lists tracks "missing" that we already own as files from another album by the same artist (Daydream 30th Anniversary: 13 of 28 tracks duplicated owned Daydream songs). `_owned_title_matches()` fetches `track?artistId=`, and any wanted track whose title key equals an owned file's key (on a *different* album) is skipped and logged ("Skipping N track(s) already owned..."). Key = title minus a junk leading "2- " number and safe tags like "(Remastered)"; live/remix/mix/feat tags stay in the key, so those distinct recordings are still downloaded. Fails open if the Lidarr lookup errors. Not applied to manual queueing (`ignore_backoff`) or `force`; `skip_owned_titles: false` in the app config disables. Skipped tracks stay Wanted in Lidarr; an album whose remaining tracks are all skipped logs "Nothing to download" and re-enters the scheduler only after the normal cooldown. Tested live against the Daydream 30th album (tracks forced unowned): 13/28 matched.

**Duplicate-edition guard (Nov 23, `edition_guard.py` + `scheduler.py`):** the scheduler skips a missing
album when another album by the same artist has the same title once edition words are stripped
("Daydream (30th Anniversary)" vs "Daydream") and is already >=50% owned, and says so once in
#media-alerts ("duplicate edition skipped"; queue by hand if wanted). Fails open on any Lidarr error;
turn off with `scheduler_skip_owned_editions: false` in the app config. Why: MusicBrainz lists
deluxe/anniversary/"collection" re-releases as separate release groups, Lidarr shows them as separate
albums, the scheduler fills the one not owned, then MusicBrainz merges them, Lidarr drops the extra
album and its files are stranded and duplicate owned tracks (13 albums, Oct-Nov 2026). `edition_guard.py`
is a new bind-mounted file (no .orig): changing it needs `docker compose restart`; tests:
`python3 patches/test_edition_guard.py`. Its companion is the audit's daily "vanished albums" report
(scripts/lidarr-ytdl-audit.py `report_vanished_albums`): albums Lidarr no longer has whose
downloader-named files are still on disk are posted once to #media-alerts. Report only.

**Right-song guard (Dec 4 2026, `fingerprint.py` + `match_guard.py` + `processing.py`, #92):**
- *Problem:* upstream `verify_fingerprint` accepted any file whose best AcoustID score was >= 0.98
  "despite MBID mismatch". That score says how sure AcoustID is about *which* recording the audio
  is, not that it's the one we wanted, so any well-known song with a similar title passed. Ye "G.O.O.D.
  Morning, G.O.O.D. Night" got 12 wrong songs this way (Rayburn Anthony, the band Chicago, Rita Ora,
  Wyclef Jean...). The library-wide audit found 50 such wrong songs.
- *Fix 1 (`fingerprint.py`, new patch, `.orig`/`.diff` alongside):* when `expected_title` is passed,
  that branch accepts only if some AcoustID recording on a result >= `threshold` (0.85) has a close
  title AND shares an artist with the track (`match_guard.close_recording`). It looks at every listed
  recording, not just the best: Sinatra fingerprints often list a Bing Crosby cover first. Otherwise
  the result is `mismatch`, and the existing mismatch path runs (official album: keep; `_same_song`
  last resort; else ban and try the next candidate). The exact-id and release-group branches are unchanged.
- *Fix 2 (`processing.py`):* an AcoustID "no data" upload from a non-trusted uploader is rejected and
  banned when its YouTube title doesn't name the track (`match_guard.upload_names_track`):
  "Yugo Se Shapit Manav" for "YUGO". `_same_song`'s artist cue is now whole-word.
- *Measured on the downloader's history (Dec 4):*
  - Fix 1 rejects all 50 known-wrong id-mismatch accepts plus 83 title-only matches (mostly covers).
    It keeps 445 good ones and wrongly rejects 1 (Akon "QUE CALOR").
  - Fix 2 fails 18 of 887 unidentified keeps, nearly all wrong (a karaoke "In the Style of P. Diddy",
    "Sorry Seems to Be the Hardest Word" for Sinatra "Sorry").
  - It can't catch wrong songs that AcoustID itself has under the right title (Sinatra "Talk to Me" =
    Elmore James): the library audit and a listen catch those.
- *Known cost:* an artist credited differently in MusicBrainz and AcoustID (Lidarr "Ye", AcoustID
  "Kanye West") fails the artist test on this branch only. Exact-id and release-group matches
  still pass. The track then goes to the next candidate or stays Wanted, which beats a wrong song.
- Tests: `python3 patches/test_match_guard.py`. New bind-mounted files need `docker compose up -d`.
  **Rollback:** delete the two volume lines (`fingerprint.py`, `match_guard.py`), `git checkout`
  `processing.py` from before this commit, `docker compose up -d`.

**Owned-title skip narrowed (Dec 4 2026, `edition_guard.skips_owned_titles` + `processing.py`):** the
Nov 17 skip now applies only when the wanted album is a compilation/soundtrack/DJ-mix, a single/EP, or
an extra edition of a mostly-owned album (`owned_sibling`). An original studio album always downloads
every track, even songs owned on a greatest-hits album. Why: Dido "Life for Rent" was left with 8 of
12 tracks ("White Flag", "Life for Rent", "Sand in My Shoes", "Don't Leave Home" were on Greatest
Hits), and Jay wants studio albums complete. "Live" and "Remix" albums don't count as reuse: those
are different recordings under the same titles. If the album lookup fails, the downloader no longer
skips anything (it downloads every track). Tests: `python3 patches/test_edition_guard.py`.

# app.py: yt-dlp startup update loop (Dec 7)

`app.py` replaces `/app/app.py`. `_startup_ytdlp_update` compared the installed yt-dlp
version ("2026.12.06") with PyPI's normalized one ("2026.12.6") as text, never matched,
and restarted itself about once a second after any recreate. The patch compares the
versions as integer tuples. `app.py.orig` / `app.py.diff` as for the other patches.
**On an image bump:** diff `app.py.orig` against the new `/app/app.py`; drop the patch if upstream fixed it.

# Too-long check (#95, Dec 7)

`_too_short` only judged shortness, so a right-song upload with a music-video intro
(Dierks Bentley +17 s and +12 s, Kenny Chesney "Summertime" +28 s) passed: the *listed*
length matched MusicBrainz, the stream served did not. `match_guard.too_long` now
compares the measured file with the MusicBrainz length. More than `duration_tolerance`
(10 s) over is a problem; version-tagged titles (live, extended...) get 10% extra.
Over by more than 25% the candidate is rejected and its URL banned; over by less it is
held as a last resort (like a shorter cut), so a clean upload wins and an intro'd one
is still better than no song.

# Large albums held for manual queueing (Dec 10, `scheduler.py`)

The scheduler no longer queues an album missing more than `scheduler_max_album_tracks`
tracks (default 100, 0 = off; app config). It says so once in #media-alerts ("large album
held"); queue it by hand if wanted, which is not limited. Why: a 366-track Juice WRLD
"Sessions" album ran 6.5h on Dec 8-9, ended in a YouTube bot block, and the breaker left
the whole queue paused for 28h. Do not drop the filter above the one-pass step: a held,
never-attempted album must not defer other albums' retries.
Tests: `python3 patches/test_size_hold.py`.

# Disk guard: never re-download a file already on disk (Dec 31, `disk_guard.py` + `processing.py`)

Design: `docs/superpowers/specs/2026-12-31-ytdl-disk-guard-design.md`. Why: a Lidarr metadata
refresh can swap an album's edition and unlink its files; the tracks show missing and the
downloader fetched them all again (NITROUS Dec 12-13, Homecoming Dec 21).

Just before an album's missing tracks are downloaded (`_apply_disk_guard` in
`process_album_download`, so scheduler, hand-queued and client-grab albums alike), the artist's
folder is searched for audio files Lidarr does not track:
- **Clear match** (same title and version markers, within 3 s, in this album's folder and tags,
  linked to no artist, one best copy: lossless, then bitrate): linked in Lidarr with ManualImport, checked afterwards, not downloaded.
- **Unsure** (right title, but length/version differs, two equal copies, no known length, another album's folder or tags, or possibly
  linked to another artist): not
  downloaded, and named once in #media-alerts ("Maybe already on disk"; remembered in
  `/config/disk_guard_reported.json`). Queueing by hand does not override this: link the file in
  Lidarr, or move it out of the artist's folder.
- **Check failed** (Lidarr or `/music` unreadable or empty): nothing is downloaded for that album
  this run; logged as an album error, retried after the normal cooldown.

Details: a qualifier that only repeats the album's name ("- Homecoming Live") is not a version
difference. On a Various Artists album, and for "Intro"/"Interlude"/"Skit" titles, only files of
that same album count. Two tracks with the same title and length need the file's track-number tag.
Files are listed per artist, so one linked to another artist (Big Sean's "Mercy" in Ye's folder)
looks untracked. A clear match is linked only if it is in `trackfile?unmapped=true`, or if a fresh
look at every artist's files (778 requests, about 40 s, made only when needed) shows nobody has it;
if any of those requests fails it is held. The second test is needed: on Dec 31 none of the 56
HOMECOMING and NITROUS originals were in the unmapped list. Lidarr's quality field is worked out
from the file, because asking Lidarr (GET manualimport) took 42 s for 80 files and the app gives up
at 30 s.

Not covered: pasting a YouTube URL for one track, and playlist imports (both explicit choices).

Linked files are safe from cleanup: the downloader only deletes its staging folder, and the audit
deletes only files more than 10 s off MusicBrainz (linked ones are within 3 s). The audit's
`link_unlinked` now skips tracks that already have a file, or it could have swapped a linked
original for the leftover YouTube copy. Its rename step moves covers and other leftovers only out
of a folder with no audio left in it, so it cannot carry off another album's files.

Off: `DISK_GUARD=false` in the compose `environment`. It is not an app-config key because the
app's `load_config` drops keys it does not know from `config.json`.
Tests, each on its own: `python3 -m unittest test_disk_guard`, `python3 -m unittest
test_disk_guard_wiring` (from `patches/`), `python3 scripts/test_lidarr_ytdl_audit.py`.
New bind mount: needs `docker compose up -d`. **Rollback:** the off switch, or `git revert`.
