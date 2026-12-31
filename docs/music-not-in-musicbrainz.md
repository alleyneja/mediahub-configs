# Adding albums that are not in MusicBrainz (YouTube Music import)

Lidarr and lidarr-downloader only handle albums MusicBrainz knows. Some albums are
missing there (Trini parang compilations, some mariachi releases), so they need a
separate route. `scripts/ytm_album_import.py` is that route. Dec 23 2026: used for
Strictly Parang Vols 1-III, Parang Soca Christmas (and Vol. 3), Navidad en America,
Merry-Achi Christmas and 20 Grandes Exitos de Navidad (~145 tracks, no bot checks).

## How to use

1. Find the album on music.youtube.com and get its album id (`MPREb_...`, the browse id
   in the album page URL, or via ytmusicapi search).
2. Check what it would do: `scripts/ytm_album_import.py MPREb_xxx --dry-run`
3. Run it: `scripts/ytm_album_import.py MPREb_xxx MPREb_yyy` (albums run one at a time,
   ~1 minute per track).

It skips albums already in the library, copies finished albums to
`/mnt/media/music/<Artist>/<Album> (<Year>)/`, checks the file count, removes the
downloader's temp copy, and asks Plex (on r9) to scan only that artist folder.

## Why it goes through the downloader

Plain yt-dlp gets HTTP 403 with no audio. The downloader's playlist importer
(`POST /api/youtube/playlist/download`) tries several YouTube clients (`android_music`,
`tv_embedded`, ...) and recovers from the 403s. Every track still logs one 403 first;
that is normal.

## Gotchas

- The downloader runs one job at a time. A second POST while it is busy returns 409, and
  `POST /api/download/stop` empties the whole queue, not just the current album.
- `playlist_to_library` is off in the downloader config, so imports land in
  `/mnt/media/downloads/complete/lidarr-ytdl/` and the script does the copy.
- Compilations of famous songs (e.g. Motown Christmas) are slow when matched per track:
  AcoustID rejects wrong recordings and the downloader retries up to 8-10 candidates.
- Plex shows new albums within about an hour on its own scan, but posters can lag by
  hours because the metadata refresh queue can hold thousands of items.
- These albums are not tracked by Lidarr. Nothing registers them there.

Related: [adding the album to MusicBrainz](musicbrainz-contribution.md), issue #107.
