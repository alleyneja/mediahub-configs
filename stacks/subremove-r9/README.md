# subremove-r9: remove burned-in Russian subtitles from the telenovela downloads

Added 2026-12-10. The only full Spanish-audio copies of three telenovelas are Russian TV recordings with
Russian subtitles painted into the picture. This queue paints over them with LaMa on r9's GPU.

| Part | Runs on | What |
|---|---|---|
| `subqueue.py` | r9, cron every 10 min under flock | one finished episode at a time; pauses while Sunshine (game streaming) is in use; Plex playback does not pause it (2026-12-12) |
| `import_cleaned.py` | production, cron every 15 min | Sonarr import of cleaned copies; Discord alert on failure |
| `shows.json` | both | which series, and the strip (ymin ymax xmin xmax) to clean |

## Do not "tidy" these
- **The four torrents are in qBit category `novela-clean`, not `tv`.** In `tv`, Sonarr imports a finished
  torrent over the cleaned episodes and the Russian text comes back.
- **The 25 fps re-encode before removal** is needed: fed the AVI directly, the tool lost frames.
- **The `lama_inpaint.py` patch** (applied by the script): upstream drops frames when it finds nothing to mask.
- The tool container runs with `--network none` on purpose (third-party image).
- `propainter` mode produced black boxes on the 5070 Ti. Do not switch to it.

## Known limits
- Spanish on-screen captions and credits inside the strip are wiped too (accepted: Plex has the cast).
- `What Life Took from Me` has `"area": null` and is held until its first episode is downloaded and the
  text position measured from a frame. Set the area, commit, `git pull` on r9.

## Install / verify
r9 cron: `*/10 * * * * flock -n /tmp/subremove.lock python3 ~/mediahub-configs/stacks/subremove-r9/subqueue.py >> ~/subremove-queue/queue.log 2>&1`
production cron: `*/15 * * * * flock -n /tmp/subremove-import.lock python3 ~/mediahub-configs/stacks/subremove-r9/import_cleaned.py >> ~/logs/subremove-import.log 2>&1`
Needs `scripts/subtitle-gate.env` (webhook) and the image `eritpchy/video-subtitle-remover:1.4.0-cuda12.8` (20 GB).
Check: `tail ~/subremove-queue/queue.log` on r9. Tests: `python3 -m unittest test_queue`.
Originals stay in the torrent folders, so any episode can be redone: remove its key from `~/subremove-queue/state.json`.

## Steps aside for audio conversion (2026-12-11)
`subqueue.py` also treats `/mnt/media/downloads/.pause-subremove` as "busy" (ignored if older than 3 h).
`scripts/add-stereo-audio.sh` (issue #97) creates it while it converts library files, and first waits
for the episode r9 is cleaning to finish. Why: the UPS (330 W, shared by all five devices) beeped when
the GPU cleaning and big NAS copies ran together. A marker left by a crashed job expires on its own;
delete the file by hand to resume sooner. Only checked between episodes, never mid-episode.
