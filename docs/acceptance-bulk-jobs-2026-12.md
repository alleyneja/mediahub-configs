# What "done" means for the December 2026 bulk jobs

Written 2026-12-12, while the jobs were running. Check each job against this when it finishes and record the
result on its issue.

## Every job

- [ ] **Nothing unaccounted for:** done + skipped (with a reason) + failed + still waiting = the starting list.
- [ ] Every skipped or failed item has a next step: retry, fix, or leave as it is (with why).
- [ ] Spot checks by a person: 5 picked at random, plus any listed under "also check".
- [ ] Result posted on the issue, with counts.

## 1. Stereo AAC track (issue #97)

Start: 1661 files in `~/audio-batch/list.json`. Log: `~/audio-batch/done.tsv` (OK / SKIP reason / FAIL).

| Check | How |
|---|---|
| Same length, one added track | automatic, before the original is replaced |
| Stereo AAC is the first track | automatic; a file only counts as OK if so |
| Plex has AAC selected | sample 20 OK files through the Plex API |
| Sounds right | person: quiet dialogue and a loud scene |

Also check: at least one 7.1 source and one anime.
Known leftovers: mp4 files (296 at the start; the converter is mkv only), and files whose default language
could have changed.
Not checked automatically: how it sounds. Originals are deleted once a file passes, so a bad one is re-downloaded.

## 2. Subtitle repairs (issue #98)

Start: 92 movies and 113 episodes that ended "unresolved" although a subtitle had passed before.
Movie log: `~/subtitle-sweep/requeue-20261212/movies.log`. All results: `~/subtitle-sweep/ledger.jsonl`.

| Check | How |
|---|---|
| Timing matches the speech | automatic (sample sections of the film) |
| Each title ends repaired, already fine, or unresolved | latest ledger entry per title |
| Words are right | person: a few minutes at the start, middle and end |

Also check: titles repaired with audio-generated subtitles where the language was detected as something other than
what is spoken (the log says "translate <language> audio"), and the loosest passes.
Known leftovers: movies skipped because they were being watched (`STOP` in the log) need another run.

## 3. Burned-in subtitle removal (issue #96)

List: the shows in `stacks/subremove-r9/shows.json` that have a measured area.
State: `/mnt/media/downloads/complete/manual/cleaned/queue-status.json` (done / failed).

| Check | How |
|---|---|
| Same number of frames, has sound | automatic, per episode |
| Cleaned copy is the one in Plex | Sonarr file matches the cleaned copy |
| Russian text is gone | person: intro, middle and credits of a few episodes per show |
| Nothing else smudged | person: same episodes, bottom third of the picture |

Known leftovers: shows with no measured area are skipped until measured.

## After all three

- [ ] Move r9 back onto the UPS and turn the GPU power cap back on (issue #100).
