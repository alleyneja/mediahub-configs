# MusicBrainz contribution pipeline (mediahub-issues #107)

Status: awaiting approval.

## Intent
Music we know exists but MusicBrainz (MB) lacks cannot be tracked by Lidarr. Add it to MB
so Lidarr can track it, and give something back to the data we rely on.

## Goals / non-goals
- Goal: a repeatable run per album where Claude does all the work except review and submit.
- Non-goals: Discord approval, a bot account, bulk importing.
- Anti-goals: unsupervised submission, Claude holding the MB password, invented or
  unsourced data, duplicate entries.

## Approaches
1. Script builds a pre-filled "Add release" page; the owner reviews and submits on MB. **Chosen.**
2. Same, with a Discord post first. Rejected: approval happens on MB anyway.
3. Approved MB bot account. Rejected: needs MB approval and published code; too much for a few albums.

## Design
1. Check MB (1 request/s, descriptive User-Agent) for the artist, release group and release.
   A busy or failed search counts as "unknown", never as "not there".
2. Gather title, artist credits, track list, durations, year, label and barcode where known,
   each with a source.
3. Generate a local HTML file that POSTs the data to https://musicbrainz.org/release/add,
   with an edit note that lists sources and says Claude prepared the entry.
4. The owner opens it, checks every field and submits from their own MB account.
5. Claude confirms the release exists, waits for Lidarr's metadata source to see it, then adds
   it in Lidarr and imports the files already on disk.
6. A short runbook records the steps so any session can repeat them.

## Constraints
MB has no write API for releases. Staff position (Nov 2026): tools may seed data, but not run
without human supervision.

## Test case
Parang Lime: Latin Folk Music from Trinidad (2010), then Strictly Parang Vol IV and the artist
Paramininos.

## Left to the builder
Script layout, input format, how the Lidarr follow-up is checked.
