# lidarr-downloader: never re-download a file already on disk (approved Dec 31 2026)

**Cause.** A Lidarr metadata refresh can replace an album's tracks/edition and unlink the files. The files stay on
disk; the tracks show missing; the downloader fetches them again (NITROUS Dec 12-13, Homecoming Dec 21).

**Behaviour.** Before downloading a missing track, look at the audio files in the artist's folder that Lidarr does
not track (all subfolders, tags and file name).
- Clear match (same base title, same version markers, length within 3 s, exactly one best candidate, each file used
  once): link it in Lidarr (ManualImport, explicit trackIds, disableReleaseSwitching true, importMode move) and do
  not download. Prefer lossless, then bitrate, among equal matches of the same recording.
- Unsure (title matches but length or version differs, or ambiguous): do not download; report once on Discord.
- No match: download as before.
- If the check itself errors (Lidarr or disk unreadable): do not download that album this run; log it.

A trailing qualifier naming the album itself ("- Homecoming Live" on HOMECOMING: THE LIVE ALBUM) is not a version
difference. "live", "remix", "acoustic", "instrumental", "demo", "clean", "sped up" and similar otherwise are.

**Not in scope.** Deleting anything; changing editions; Lidarr settings.

**Alternatives rejected.** Locking editions (`anyReleaseOk` off) did not stop NITROUS; deleting untracked copies
does not stop the next switch.
