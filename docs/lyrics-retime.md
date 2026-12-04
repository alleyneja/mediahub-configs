# Lyrics re-timing (r9)

Issue: mediahub-issues #91. Script: `scripts/lyrics-retime/lyrics-retime.py`.

## Why this exists

Timed lyrics (`.lrc` sidecars, which Plex/Plexamp highlight line by line) come from LRCLIB via
`scripts/lrclib-embed-lyrics.py` on production. Volunteers timed each LRCLIB entry against their own
copy of a song, so our files ran **early**: mostly by 0.1-0.3 s, some by ~1 s. Jay noticed this on the
phone speaker and in the car. This job moves each line to where it is actually sung in *our* file.

**Plex also has its own lyrics (LyricFind)** for many tracks, as a second stream. On Cruel World it ran
~1.3-2 s early. Jay's player shows our `.lrc` (he heard the fix), so don't delete our sidecars thinking
LyricFind covers it.

## How it works

1. **Separate vocals:** Demucs `htdemucs` splits out the vocals. `htdemucs_ft` was tested: no gain and slower.
2. **Align:** WhisperX forced alignment with `facebook/wav2vec2-large-960h-lv60-self` places the known
   lyric text on the vocals, in one pass over the whole song. Per-line windows were tried and are WRONG:
   each line snapped to the previous line's vocals.
3. **Safety rule:** a song is changed only if >= 60% of lines agree within 0.5 s on a common shift and that
   shift is <= 3 s. Otherwise the file is kept as is (different recording, live version, lost alignment).
4. **Lead:** each line is shown **0.2 s early**. Jay tuned this by ear: 0.0 sounded late, 0.2 "almost dead on".
5. **What changes:** only timestamps. Text, blank break lines and line order are kept.

Pilot scoring, 25 songs against vocal onsets: original 8/18 songs within 0.2 s, WhisperX 16/18,
stable-ts 15/18 (lost its place on 3 songs), lyric-align poor on English. Details are in #91.

**Looks wrong but is deliberate:**
- `MAX_SECONDS = 360`: tracks over 6 minutes (~720, about 3%) are skipped. Whole-song alignment memory
  grows with length: 7 minutes peaked at 13.4 of 16 GB, and the next song's separation runs alongside.
  Fix later by aligning in sections, not by raising the cap.
- Words are mapped to lines by character matching, not word counts. WhisperX's sentence splitter can cut
  inside a token and repeat a character (J. Cole "Ready '24": `(Us?),`).
- "kept" songs are left alone on purpose.

## Where things are (r9)

| What | Where |
|---|---|
| Python env | `~/lyrics-retime/venv` (build: `scripts/lyrics-retime/setup-venv.sh`) |
| Progress / dedupe | `~/lyrics-retime/state.db`: (sha1, path) of every `.lrc` judged, so each is done once; content the job wrote is recognised at any path (Lidarr renames). Keyed on path too: album + compilation copies often share identical lyrics but not audio. Also a stat cache so the nightly scan doesn't re-read ~22k files (8.5 min) |
| Originals | `~/lyrics-retime/backup/<path under /mnt/media/music>`, written once, never overwritten |
| Log | `~/logs/lyrics-retime.log` |
| Cron | `15 9 * * *` with `flock -n /tmp/lyrics-retime.lock`: after production's 04:30 nightly / Sun 06:30 lrclib runs |
| Models | `~/.cache/huggingface`, `~/.cache/torch` |

**GPU memory is capped at 9 GB** (`RETIME_VRAM_GIB`, Dec 3 2026; 7 GB was tried first and 5 of 30
songs, all dense rap, failed needing one more ~2 GB block for alignment, because the next song's
separation runs at the same time). Uncapped, the bulk run peaked at
10 of 16 GB and SubGen (Bazarr) and ebook2audiobook died with CUDA out-of-memory. A song that needs
more than the cap logs `ERROR ... OutOfMemoryError`, keeps its original lyrics and is retried later.
If there are many of those, raise the cap a little before shortening `MAX_SECONDS`.

The job pauses while a Sunshine client is connected or the GPU video encoder is busy (game
streaming), then resumes. One lock is shared by the cron and any manual or bulk run.

## No Plex rescans

The script does not ask Plex to rescan (`--plex` is off by default since Dec 3 2026). Plex reads an
existing `.lrc` from disk every time lyrics are requested, so a re-timed file shows up right away.
A rescan only matters for a *new* sidecar, and this script only rewrites existing ones. Rescans
also cost a lot: when any Music scan finishes, Plex re-queues all ~670 artists for a metadata
refresh. Per-album rescans during the bulk run piled ~16k items into that queue, which held up
every other refresh on the server (e.g. a movie Fix Match stayed half-applied).

## Verify

- `grep -E "FIXED|KEPT|ERROR" ~/logs/lyrics-retime.log | tail`
- `sqlite3 ~/lyrics-retime/state.db "select verdict,count(*) from judged group by 1"`
- For a song, compare the first line in Plex (`/library/streams/<id>`, JSON `Line[].startOffset`) with the `.lrc`.

## Undo

- **One file:** copy `~/lyrics-retime/backup/<rel path>` over `/mnt/media/music/<rel path>`.
- **Everything:** `cd ~/lyrics-retime/backup && find . -name '*.lrc' -exec cp {} /mnt/media/music/{} \;`
  Then remove the cron line, so the job doesn't re-time them again.
- **Pilot songs:** the three pilot songs (Cruel World, Trouble, Freedom Homecoming Live) also have
  copies in production's `~/logs/lyrics-align-pilot-20261202/` (original, v1, v2).

## Recover / rebuild

On a new r9: `git pull`, run `scripts/lyrics-retime/setup-venv.sh`, and add the cron line. Without
`state.db` the job re-judges everything. That is harmless, because already-fixed files align to ~the
same place, but it takes days. Without `backup/` you lose the ability to undo, so back it up with the
rest of r9's home if you care.
