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

   It records `folder` (relative to `/mnt/media/music`), which step 9 needs.

2. **Research and fill.** The files came from YouTube Music, so their tags and durations
   are one source, not confirmation.
   - Check the **track count**, order, titles and credits against a source outside our files.
     Apple Music (`itunes.apple.com/lookup?upc=...&entity=song`) and Deezer
     (`api.deezer.com/album/upc:...`) give credits and the barcode. They and YouTube get
     the same feed from the distributor, so agreement between them only shows our copy
     matches it. Look for something else (MusicBrainz, Discogs, a CD cover, a review).
   - **Confirm the year.** It is the date of this release. A `℗` year is when the
     recording's rights date from, not when this release came out. If a source gives the
     full date, add `month` and `day` (numbers).
   - For a label already on MusicBrainz, add its `label_mbid` after checking its page shows
     it is the same label.
   - Split a combined artist credit only where a source lists the names separately, with a
     `join` such as `", "`, `" & "` or `" feat. "`.
   - Add an artist `mbid` only if you are sure it is the same act. A shared name is not enough.
   - Put the URLs you used in `sources`, then empty `needs_review`.

3. **Check** for duplicates: `scripts/mb_seed.py check docs/musicbrainz/<album>.json`.
   MusicBrainz is often busy; rerun after a minute or two.
   - A title match is ignored when both titles state a volume number and the numbers differ
     ("Vol 2" is not "Vol. 1"); barcode and artist matches still stop the check.
   - A match on an **artist** name also stops it. If it is the same act, add the `mbid` and
     check again.
   - If it is a different act with the same name, a person opens the artist's page and
     confirms that. Only then list its id in `different_artists` (a top-level list of artist
     MBIDs) and check again. It is never sent to MusicBrainz, and a new artist with the same
     name, or any release, release group or barcode match, still stops the check.
   - For any other match, or if the search never gets through, a person must open the matches
     and confirm the release is not there. Only they may then use `--force` in step 5. Claude
     does not.

4. **Artists first**, for any credit with no `mbid`. Creating them from these links
   saves typing each one into the release form. In the album file give each such credit a
   `new_artists` entry:

       "new_artists": {"La Divina Pastora": {"sort_name": "Divina Pastora, La",
                                             "disambiguation": "Trinidad parang"}}

   - `sort_name` follows the [sort name style](https://musicbrainz.org/doc/Style/Artist/Sort_Name):
     a leading article moves to the end, a person is "Family name, Given name".
   - Fill `type` (`person` or `group`), `area`, `gender` and `begin_year` whenever a source
     supports them, and cite that source in `sources`. Never infer gender from a name. Leave
     unknown fields out.
     - `area` is an area name such as `"Trinidad and Tobago"`. The link only types it into the
       search box: pick the Area from the dropdown list. For a group that appears only on a
       compilation of one country's folk music, that compilation supports the area.
     - `gender` is `male`, `female`, `non-binary` or `other`, and only with `type` `person`.
     - `begin_year` is a number, such as `1950`.
   - Creating the new artists inside the release editor and submitting in one go also works
     (Vol IV): step 7 checks each by name and `disambiguation`. Afterwards record their
     `mbid`s in the album file.
   - A credit that is probably another one's act takes only `{"credit_as": "<that name>"}`:
     it gets no link, and the page says the owner has to decide.

   Re-run `check`, build the page (next step) and the owner opens `https://mb.lan/`, follows
   each "Add artist" link, confirms the artist is not already there, presses "Enter edit" and sends back the new
   artist links. Add those `mbid`s to the credits, check again and build a new page: only
   that page is used for the release.

5. **Page:** `scripts/mb_seed.py page docs/musicbrainz/<album>.json --publish`.
   It needs a clear check from the last 24 hours on the unchanged file. The page is listed at
   `https://mb.lan/` (served by Caddy). Publishing an album with the same title replaces its page.

6. **Owner submits.** Re-run `check` right before submitting, as someone may have added
   the release since. Then:
   - Log in at musicbrainz.org first, in the same browser.
   - Open `https://mb.lan/`, pick the album and press "Open in MusicBrainz".
   - MusicBrainz asks you to confirm a form sent from `https://mb.lan` (that is our page):
     press Continue.
   - If it says "This page has expired", go back to our page and press the button again.
   - Compare every field. Pick the label from the search results.
   - Every artist should already have its `mbid` (step 4). Never pick an existing artist
     just because the name matches: only if its page shows it is the same act. If unsure,
     stop and ask.
   - Press "Enter edit" and note the release's ID (the last part of its URL).

7. **Verify** what was entered, before telling anyone it is done:

       scripts/mb_seed.py verify docs/musicbrainz/<album>.json <release-mbid>

   It only reads. It compares the title, date, barcode, country (if `album.json` has one),
   track count and order, plus each track's title, length (within a second), credited names,
   join phrases and artist ids. The same title, length and credits are compared on each
   track's **recording**, which has its own. Check by eye the label, format, status, types,
   and the country if `album.json` has none.
   On `ok` the album's page is also removed from `https://mb.lan/`, so it cannot be submitted
   a second time; a `kept` or `warning` line means check that page and remove it by hand.
   - `ok` (exit 0): everything compared matches. The album is also queued for step 9. If a
     `warning: not queued` line appears (for example an older `album.json` with no `folder`),
     or for an album verified earlier, queue it by hand:

         scripts/mb_seed.py queue docs/musicbrainz/<album>.json <release-mbid> --folder "<Artist>/<Album (Year)>"

   - `differs`: open each line on MusicBrainz. Either the entry is wrong and the owner fixes
     it (recordings are edited separately from tracks, and an edit may wait for a vote:
     run it again later), or MusicBrainz is right and `album.json` is updated with a source.
   - `unknown`: MusicBrainz was busy or the answer unreadable. Run it again; it is not `ok`.
   - A credit with no `mbid` passes only if the artist has that name and the `disambiguation`
     in `new_artists`. One with `credit_as` is expected under that other name.

8. **Status:** after submitting, run `scripts/mb_seed.py status <release-mbid>`. New entries
   usually take hours to reach Lidarr, sometimes longer, so `Lidarr: no` at first is normal.

9. **Add and import: automatic.** `scripts/mb_lidarr_import.py` runs hourly on prod:

       48 * * * * flock -n /tmp/mb-lidarr-import.lock python3 /home/jay/mediahub-configs/scripts/mb_lidarr_import.py >> /home/jay/logs/mb-lidarr-import.log 2>&1

   It waits until Lidarr has the release group (one Discord note after 48 hours). Adding an
   album makes Lidarr scan the artist folder, which links and retags files by itself, so
   **before** adding, every audio file is checked against the verified MusicBrainz release:
   same count, each file's track number and title match one track, every length within 3
   seconds. It waits until Lidarr's copy of the album includes that release, and holds if
   Lidarr would use another edition by default (add it by hand then, as in step 10). Then it
   adds only that album (monitored, no search), waits for the scan, and checks what
   Lidarr linked. Files the scan left are imported only on a clean match with no rejections.
   When every track has the right file it asks Plex to scan, posts to Discord and drops the
   entry. It never deletes or replaces a file.
   - Anything else posts one note saying what Lidarr now has, and **holds** the entry. A
     failed pre-check adds nothing. After an add, Lidarr's scan may already have linked some
     files. An album it had added stays in Lidarr, monitored: unmonitor or delete it if it should not be
     downloaded. After fixing the cause: `scripts/mb_lidarr_import.py --retry <release-group-id>`.
   - Not handled (held): an artist who is not yet in Lidarr, audio in subfolders
     (multi-disc), files Lidarr already tracks, a partly imported album.
   - See what it would do: `scripts/mb_lidarr_import.py --dry-run`.
   - Queue: `~/.local/state/mb-lidarr-queue.json`. An unreadable queue is left untouched and
     reported once.
   - Off switch: remove the cron line, or `touch ~/.local/state/mb-lidarr-import.PAUSE`.

10. **Fallback: by hand**, if the job holds an album. Add New in Lidarr, search
    `lidarr:<release-group-id>` (printed by `status`) and add that one album. For a
    compilation the artist is Various Artists, which is already in our Lidarr. Keep it on the
    "None" metadata profile so it does not pull in every compilation. Then manual import
    (Wanted > Manual Import, folder `/data/music/<Artist>/<Album (Year)>` as Lidarr sees it).
    Check the track matching before confirming; importing may rename the files. The job
    leaves a held entry alone: `--retry` it afterwards and the next run drops it.
