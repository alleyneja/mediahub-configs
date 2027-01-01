# Scheduled Lidarr add-and-import for MusicBrainz submissions

Issue #107. Approved by the owner Jan 1 2027. Follows
docs/superpowers/specs/2026-12-31-musicbrainz-contribution-design.md.

## Why
After a release is verified, someone still has to ask Claude to check whether Lidarr
has it, then add and import it. A job should do that.

## Flow
1. `mb_seed.py verify` ends "ok" -> the album is queued. The queue is a JSON file
   outside the repo (default ~/.local/state/mb-lidarr-queue.json, env MB_QUEUE_FILE).
   Entry: release MBID, release group MBID, folder relative to /mnt/media/music,
   title, queued time. The folder comes from a new `folder` field in album.json,
   which `draft` records. No folder, or release group lookup failed: print a warning,
   verify stays "ok". A manual `queue` command/flag covers albums verified earlier.
2. `scripts/mb_lidarr_import.py`, cron hourly under flock:
   - Lidarr does not have the release group (`album/lookup?term=lidarr:<rgid>`): wait.
     Older than 48h: one Discord note, keep waiting.
   - Otherwise add only that album (monitored, no search, as part of its existing
     artist) and preview a manual import of the folder.
   - Import only if EVERY audio file in the folder maps to its own distinct track of
     that album, no rejections, every duration within 3s of the track, and the file
     count equals the track count. Never partial, never delete or overwrite anything.
   - Anything else (including artist not in Lidarr): import nothing, one Discord note
     saying why, mark held. Held entries are not retried until `--retry <rgid>`.
   - Success: confirm track file count, partial Plex scan of the folder, Discord note,
     remove from queue. Already fully imported: remove quietly.
   - Transient errors (Lidarr down, timeouts): leave queued, log, no Discord spam.
   - `--dry-run` changes nothing, in Lidarr, the queue or Discord.

## Reuse
Discord: same method and webhook env file as scripts/lidarr-ytdl-audit.py.
Plex scan: plex_scan() in scripts/ytm_album_import.py.
Lidarr: http://127.0.0.1:8686/api/v1, key read at run time from the container
(`docker exec lidarr` on /config/config.xml), never printed or stored.
Path mapping: /mnt/media/music on the host is /data/music in Lidarr.

## Off switch
Remove the cron line, or `touch ~/.local/state/mb-lidarr-import.PAUSE`.
