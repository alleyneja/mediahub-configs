# *arr recycle bins

Set Dec 3 2026. The setting lives in each app's database (Settings > Media Management > Recycling Bin),
not in this repo, so this file is the record.

| App | Recycle bin (container path) | Host path | Cleanup |
|---|---|---|---|
| Lidarr | `/data/.recycle-bin/lidarr` | `/mnt/media/.recycle-bin/lidarr` | 7 days |
| Radarr | `/data/.recycle-bin/radarr` | `/mnt/media/.recycle-bin/radarr` | 7 days |
| Sonarr | `/data/.recycle-bin/sonarr` | `/mnt/media/.recycle-bin/sonarr` | 7 days |
| Bookshelf (ebooks) | `/data/.recycle-bin/bookshelf-ebooks` | `/mnt/media/.recycle-bin/bookshelf-ebooks` | 7 days |
| Bookshelf (audiobooks) | `/data/.recycle-bin/bookshelf-audiobooks` | `/mnt/media/.recycle-bin/bookshelf-audiobooks` | 7 days |

## Why

On Dec 3 2026, a Lidarr `ManualImport` with `replaceExistingFiles: true` for 3 relabeled tracks of
Bow Wow "Doggy Bag" deleted the album's other 10 tracks. With no recycle bin, Lidarr deleted them
permanently ("Recycling Bin has not been configured, deleting permanently"). They were restored from
the original Usenet release (#92). Only Radarr had a bin (`/data/.recycle-bin`, empty); it moved into
its own subfolder.

**Lidarr gotcha:** `replaceExistingFiles: true` replaces the whole album, not just the imported
tracks. For a partial import use `false`, and delete the target trackfile records first.

## Don't "fix"

- The bins sit under `/mnt/media`, the same filesystem as the libraries, so a recycle is a rename and
  not a copy. Plex libraries point at `/mnt/media/{movies,tv,music,...}`, so `.recycle-bin` is never
  scanned.
- 7 days of movie upgrades can hold a few hundred GB. If space gets tight, lower the days rather than
  turning the bin off.

## Verify

- `curl -s -H "X-Api-Key: $KEY" http://127.0.0.1:8686/api/v1/config/mediamanagement | jq '.recycleBin,.recycleBinCleanupDays'`
  (Radarr/Sonarr: port 7878/8989 and `/api/v3`; Bookshelf: 8787/8789 and `/api/v1`)
- After a delete, the file shows up under `/mnt/media/.recycle-bin/<app>/<original folders>`.
  Tested on Lidarr Dec 3 with the Notorious B.I.G. disc 5 relabel.

## Restore

Move the file back to its folder, then run a rescan of that folder in the app. For Lidarr, use
`RescanFolders` on the album folder, not a full rescan, which fails (#93).
