# Sonarr — "Streaming Minimums" quality profile

Sonarr stores quality profiles in `sonarr.db`, not in this repo. This file records
deliberate changes so they can be reproduced after a restore.

## 2026-08-02 — stop perpetual upgrade re-downloads

**Symptom:** Sonarr repeatedly re-downloaded episodes already in the library.
Since 2026-07-01, 690 of 1,708 grabs (40%) were for episodes it had already imported.

**Cause:** two settings on profile 1 kept nearly every episode permanently
"upgrade eligible":

- Quality cutoff was `Bluray-1080p`, the top of the allowed list, leaving 2,687 of
  5,693 files (47%) below cutoff and perpetually searched.
- `minUpgradeFormatScore` was `1`, so a one-point custom-format gain justified a
  full re-download. Most gains came from `x265` (+25) or `Dual Audio` (+50) —
  the latter a title regex that fires on Hindi-English and Japanese-English
  releases, not Spanish.

**Changes applied** (via API, `PUT /api/v3/qualityprofile/1`):

| Setting | Before | After |
|---|---|---|
| `cutoff` | `7` (Bluray-1080p) | `1002` (WEB 1080p group) |
| `minUpgradeFormatScore` | `1` | `100` |
| `cutoffFormatScore` | `200` | `200` (unchanged, deliberate) |

`cutoffFormatScore` stays at 200 on purpose. 200 is only reachable by a release
matching both `Language: English` (+100) and `Language: Spanish` (+100), so
episodes remain in the search pool — but with `minUpgradeFormatScore=100`, only a
genuine Spanish gain triggers a re-download. Junk +25/+50 upgrades are ignored.

Note: `cutoff` must reference the group id, not the bare quality, because
WEBDL-1080p is grouped with WEBRip-1080p as "WEB 1080p" (id 1002). Those two are
therefore treated as equivalent for cutoff purposes.

**Effect:** cutoff-unmet dropped from 2,704 to 1,139 immediately.

Only 288 of 5,693 files (5.1%) actually contain Spanish audio, so the Spanish
custom format is retained as a preference rather than moved to a future
`sonarr-es` instance.

## Known unfixed issue — Sonarr/SABnzbd queue blindness

Separate from the above, Sonarr 4.0.17 intermittently fails to read the SABnzbd
queue:

```
System.ArgumentOutOfRangeException: TimeSpan overflowed because the duration is too long.
  at ...Sabnzbd.JsonConverters.SabnzbdQueueTimeConverter.ReadJson(...)
```

SAB reports a `timeleft` large enough to overflow `TimeSpan`, which throws away the
*entire* queue fetch. Sonarr then believes nothing is downloading and re-grabs
releases already in flight: 645 episode/release pairs were grabbed more than once
(903 redundant grabs), 27 of 46 recent duplicates within 60 minutes of each other.

First seen 2026-05-07; 58 occurrences on 2026-08-01, 48 on 2026-08-02.

Trigger is low throughput — newshosting connections are capped at 4 (see SABnzbd
burst-download mitigation), so a large queue produces very long ETAs. The profile
fix above should reduce queue size and therefore ETA length, but the underlying
parsing bug remains in 4.0.17. Candidate fix: bump Sonarr to 4.0.19.

## 2026-12-15 — reject German-dub releases (`German DL`) on profile 1

**Symptom:** Crime in Progress S01 episodes 1, 2, 3, 5, 6 and 8 were imported from
`...Verbrechen.in.Echtzeit.S01Exx.GERMAN.DL.DOKU.1080p.WEB.H264-SYNERGiE`. The
audio is English (German + English tracks) but the on-screen text (location cards,
the "police codes decoded" notice) is burned into the video in German. No setting
inside the file can fix that. The six episodes were replaced by hand with the
`HULU.WEB-DL...-RAWR` releases (old files are in the Sonarr recycle bin, see
`arr-recycle-bin.md`).

**Cause:** Sonarr's `Language: English` format matches any release carrying an
English audio track, so a German master with an English dub scored the same as a
native English one. Nothing penalised it.

**Change (via API, no repo file holds it):**

- New custom format `German DL (German on-screen text)`, id 11, one required release-title
  condition: `(?i)\bGERMAN\b.*(?<![-\w])(DL|DUBBED|ML)(?![-\w])`
- Score `-1000` on profile 1 (Streaming Minimums) only. The profile minimum is 100,
  so these releases are now rejected outright ("below Series profile minimum").

**Looks wrong but is deliberate:**

- The `(?<![-\w])` guard stops `WEB-DL` from matching. A title like
  `The.German.Doctor.1080p.WEB-DL` must not be penalised. Do not simplify the regex.
- Profile 4 (Anime) is intentionally left alone. Do not copy the score there without
  checking German-sourced anime.
- It is a hard block, not a preference. Manual grabs from interactive search still work
  (Sonarr only warns), so a show that exists only as a German DL release can still be
  added by hand.
- It does not touch existing files. Upgrades are off (`arr-upgrade-policy.md`), and
  about 19 shows in the library already hold German DL files (Outlander, Loki,
  The Last of Us, etc.). They were left as they are because scripted shows rarely burn
  in German text. Only documentaries and reality shows are likely to.
- *Dark* is German-original, and this rule would reject its German releases. Sonarr
  custom formats cannot be scoped per series. The show has ended and the files are
  already in the library, so this was accepted. If another German-original show is
  added, remove the score from profile 1 or give that show its own profile.

**Verify:** Settings > Profiles > Streaming Minimums shows the format at -1000. An
interactive search for any episode of Crime in Progress S01 lists the `GERMAN.DL`
release as rejected with score -900.

**Recover if lost:** recreate the custom format with the regex above and set its score
to -1000 on profile 1. Sonarr keeps this in `sonarr.db`, which is part of the
nightly config backup.
