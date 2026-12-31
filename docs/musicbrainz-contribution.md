# Adding an album to MusicBrainz

For music we know exists but MusicBrainz does not list, so Lidarr cannot track it
(issue #107). `scripts/mb_seed.py` fills in MusicBrainz's "Add release" form. It never
submits: a person checks the form and clicks "Enter edit". The data is public and
others use it, so leave out anything you cannot source.

Working files live in `docs/musicbrainz/<album>.json` (committed and public: no personal
data). The import route for the audio itself is in
[music-not-in-musicbrainz.md](music-not-in-musicbrainz.md).

## Steps

1. **Draft** from the files:

       scripts/mb_seed.py draft "/mnt/media/music/<Artist>/<Album (Year)>" -o docs/musicbrainz/<album>.json

2. **Research and fill.** The files came from YouTube Music, so their tags and durations
   are one source, not confirmation.
   - Check the **track count**, order, titles and credits against a source outside our files.
     Apple Music (`itunes.apple.com/lookup?upc=...&entity=song`) and Deezer
     (`api.deezer.com/album/upc:...`) give credits and the barcode. They and YouTube get
     the same feed from the distributor, so agreement between them only shows our copy
     matches it. Look for something else (MusicBrainz, Discogs, a CD cover, a review).
   - **Confirm the year.** It is the date of this release. A `℗` year is when the
     recording's rights date from, not when this release came out.
   - Split a combined artist credit only where a source lists the names separately, with a
     `join` such as `", "`, `" & "` or `" feat. "`.
   - Add an artist `mbid` only if you are sure it is the same act. A shared name is not enough.
   - Put the URLs you used in `sources`, then empty `needs_review`.

3. **Check** for duplicates: `scripts/mb_seed.py check docs/musicbrainz/<album>.json`.
   MusicBrainz is often busy; rerun after a minute or two.
   - A match on an **artist** name also stops it. If it is the same act, add the `mbid` and
     check again.
   - If it is a different act with the same name, or the search never gets through, a person
     must open the matches and confirm the release is not there. Only they may then use
     `--force` in step 4. Claude does not.

4. **Page:** `scripts/mb_seed.py page docs/musicbrainz/<album>.json -o <album>.html`.
   It needs a clear check from the last 24 hours on the unchanged file.

5. **Owner submits.** Re-run `check` right before submitting, as someone may have added
   the release since. Open the page, press "Open in MusicBrainz", log in, compare every
   field, then press "Enter edit". For artists with no `mbid`, the editor asks you to pick an
   existing artist or "Add a new artist": compare first. Note the release's ID (the last
   part of its URL).

6. **Status:** after submitting, run `scripts/mb_seed.py status <release-mbid>`. New entries
   usually take hours to reach Lidarr, sometimes longer, so `Lidarr: no` at first is normal.

7. **Later: add the album in Lidarr under its artist.** Add New, search
   `lidarr:<release-group-id>` (printed by `status`), and add that one album. For a
   compilation the artist is Various Artists, which is already in our Lidarr. Keep it on the
   "None" metadata profile so it does not pull in every compilation.

8. **Later: manual import** of the files we already have (Wanted > Manual Import, folder
   `/data/music/<Artist>/<Album (Year)>` as Lidarr sees it). Check the track matching before
   confirming; importing may rename the files.
