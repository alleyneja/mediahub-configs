# SABnzbd unpack + extension settings (and why Unpackerr isn't the usenet unpacker)

`/srv/docker/sabnzbd/sabnzbd.ini` is NOT tracked in this repo (it holds server
credentials and API keys). This file records the two settings that must survive a
rebuild. Changed 2026-11-29.

## The two settings

| Setting (ini) | UI location | Value | Was |
|---|---|---|---|
| `[categories] [[*]] pp` | Config → Categories → Default → Processing | `3` (+Delete) | `2` (+Unpack) |
| `[misc] ext_rename_ignore` | Config → Special → `ext_rename_ignore` | `wv, wvc, ape, dsf, dff, tak, aif, aiff, cue, mka, alac, m3u` | empty |

All named categories (music/tv/movies/ebooks/audiobooks) have `pp = ""`, so they inherit Default.

## Why — do NOT revert these

**Who unpacks what:** SABnzbd unpacks usenet downloads itself (Direct Unpack). Unpackerr
exists for *torrents* (qBittorrent has no unpacker). Unpackerr only acts on items that are in
an *arr queue under `/data/downloads`; it has no folder watch (`Folder Config: 0 paths`).

**pp=3 (+Delete):** With `+Unpack` only, SAB extracted the files but left the `.rar` set
beside them. Then (a) Lidarr/Sonarr see the rars and report "Found archive file, might need
to be extracted" — this looks like "stuck zipped" in the UI — and (b) Unpackerr extracts the
same archive a second time, collides with SAB's output ("refusing to overwrite existing
file"), extracts 0 files, yet logs "Extraction Finished". SAB only deletes the archives after
a *successful* unpack, so a failed unpack still leaves them for retry.

**ext_rename_ignore:** SAB's Deobfuscate step treats any extension not on its built-in
"popular" list as obfuscated and appends whatever puremagic guesses. `.wv` (WavPack), `.ape`,
`.dsf`, `.dff`, `.tak`, `.aiff`, `.cue` are not on that list (checked in SAB 4.5.5,
`sabnzbd/utils/file_extension.py`). Result: `A1.The Look.wv` → `A1.The Look.wv.wvp`. Lidarr
doesn't recognise `.wvp` as audio, so the album never imports. `.flac/.mp3/.m4a/.ogg/.opus/.wav`
are already on SAB's list.

Incident that found this: Roxette – Look Sharp! (REETKEVER WavPack vinyl rip), 2026-11-29.

## Verify

```
grep -nE '^ext_rename_ignore' /srv/docker/sabnzbd/sabnzbd.ini
awk '/^\[\[\*\]\]/{f=1} f&&/^pp/{print;exit}' /srv/docker/sabnzbd/sabnzbd.ini   # pp = 3
docker logs unpackerr 2>&1 | grep "Config:" | tail -5   # 1 server, apikey:true per app
```

## Restore if lost (SAB API)

```
SK=$(grep -oP '^api_key = \K.*' /srv/docker/sabnzbd/sabnzbd.ini)
curl "http://localhost:8080/api?apikey=$SK&mode=set_config&section=misc&keyword=ext_rename_ignore&value=wv,wvc,ape,dsf,dff,tak,aif,aiff,cue,mka,alac,m3u"
curl "http://localhost:8080/api?apikey=$SK&mode=set_config&section=categories&keyword=*&pp=3"
```
