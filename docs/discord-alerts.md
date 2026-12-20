# Discord alert routing

**Status: reorganized 2026-09-15.** Previously every notifier below posted to
a single webhook/channel named `joyboy-alerts`, left over from when that
channel was created for the Joyboy trading-engine watchdog. Joyboy has since
been retired (see below), and the channel had become a hodgepodge of
unrelated alerts (outages, resource warnings, media-library notices). This
doc describes the split.

## Structure

Homelab Discord server, guild ID `1522633876550324345`, under one category:

**Alerts** (category ID `1549633458899390464`)

| Channel | Channel ID | Source | Purpose |
|---|---|---|---|
| `#service-outages` | `1549633459868401704` | Uptime Kuma | Monitor up/down for all ~39 monitored services |
| `#resource-alerts` | `1549633460971511938` | Netdata | CPU/mem/swap/disk threshold alarms |
| `#media-alerts` | `1549633462351175730` | arr-stack `notify-audio-mismatch.sh` | Sonarr/Radarr imports where the actual embedded audio language doesn't match what was grabbed |
| `#home-automation` | `1549633463231979715` | *(none yet)* | Reserved for future home-automation notifications — intentionally unwired |
| `#live-tv` | `1574238263760257054` | `scripts/livetv-viewer-log.py` on r9 | Plex Live TV stall notices with a verdict (feed stalled / r9 busy / between r9 and the viewer). Added 2026-11-22. Webhook name "Live TV", secret in r9's gitignored `scripts/livetv-alerts.env` (`LIVETV_WEBHOOK`); falls back to the `#service-outages` "Fleet Health" webhook if missing. |
| `#music-discovery` | `1574238265429467317` | discovery bot (`stacks/discovery-bot`) | Weekly album cards with Approve/Reject buttons plus its skip/failure notices. Added 2026-11-22; posts via the bot using `DISCORD_CHANNEL_ID` in `stacks/discovery-bot/discovery-bot.env` (was `#media-alerts`). Older cards in `#media-alerts` still work. |
| `#music-activity` | `1574256391122587740` | lidarr-downloader (`/srv/docker/lidarr-ytdl/config/config.json` `discord_webhook_url`), `scripts/lidarr-ytdl-audit.py` (`scripts/lidarr-ytdl-audit.env`) | Music downloader cards (Download Started/Failed/Partial, Import Partial), scheduler reports, YouTube-fallback audit. Trial started 2026-11-22 (about a week); `#media-alerts` keeps subtitles and audio mismatches. Webhook name "Music Activity". |
| `#book-conversions` | `1584260364910985367` | `stacks/ebook2audiobook-r9/scripts/booksweep.py` on r9 | Audiobook sweep: held and failed books as they happen, one daily summary. Added 2026-12-20. Webhook name "Book Conversions", `BOOKS_WEBHOOK` in r9's gitignored `ebook2audiobook.env`. |

## Where each webhook secret actually lives

None of the real webhook URLs are in this repo (it's public). Where to find
or rotate each one:

- **Uptime Kuma** → in-app, not a file. Its single Discord notification
  config (`notification.id = 1` in `kuma.db`) is applied to every monitor
  (`isDefault` + `applyExisting`), so there's only one place to edit. The
  Kuma UI has no working edit path for this without breaking the
  apply-to-all behavior; edit the DB directly instead:
  ```
  docker stop uptime-kuma
  sudo sqlite3 /srv/docker/visibility/uptime-kuma/kuma.db \
    "UPDATE notification SET config = '<json with new discordWebhookUrl>' WHERE id = 1;"
  docker start uptime-kuma
  ```
- **Netdata** → `/srv/docker/visibility/netdata/config/health_alarm_notify.conf`,
  `DISCORD_WEBHOOK_URL=`. This file lives on the host only — it isn't even
  gitignored, it's just never been copied into the repo, because it holds
  the webhook in plaintext. Restart the `netdata` container after editing.
- **arr-stack** → `stacks/arr-stack/discord.env`, `DISCORD_WEBHOOK_URL=`.
  Gitignored (`*.env`). Mounted read-only into both the `radarr` and
  `sonarr` containers at `/config/discord.env`; `notify-audio-mismatch.sh`
  sources it at run time, so no container restart is needed after editing.
  See `discord.env.example` for the expected format.
  Same `#media-alerts` webhook as `scripts/lidarr-ytdl-audit.env`, so Sonarr,
  Radarr and Lidarr alerts share one channel. The old arr-stack webhook was
  dead (404) from 2026-09-15 to 2026-10-17 and alerts failed silently. Edit
  the file in place (`cat > file`), not by rename: single-file bind mounts
  keep serving the old inode.

The music-discovery approval bot (`stacks/discovery-bot/`, see
`docs/discovery-bot.md`) also posts to `#media-alerts`: weekly album cards with
Approve/Reject buttons, plus its own skip/failure notices (moved to `#music-discovery` on 2026-11-22).

## The bot

A Discord Application + bot ("Homelab Ops") was created 2026-09-15 to
create/manage channels and webhooks via the API. It holds `Manage Channels`
and `Manage Webhooks` on the Homelab server only. Its token lives in
`scripts/discord-bot.env` (`DISCORD_BOT_TOKEN=`, plus `GUILD_ID=` for
convenience) — gitignored via the repo's blanket `*.env` rule, same as
every other secret in this repo. Never paste it into a tracked file.

To add a webhook to a new channel later (e.g. wiring up
`#home-automation`), source that file and:

```
curl -X POST "https://discord.com/api/v10/channels/<channel_id>/webhooks" \
  -H "Authorization: Bot $DISCORD_BOT_TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"<Webhook Name>"}'
```

The response's `id` and `token` fields combine into the webhook URL:
`https://discord.com/api/webhooks/<id>/<token>`.

## Retired: joyboy-watchdog

`joyboy-watchdog.sh` (cron, every minute, `/home/jay/joyboy-watchdog.sh`)
posted Joyboy engine up/down alerts to the shared webhook. Removed
2026-09-15 — the Joyboy project is no longer active enough to justify it.
Removed: the cron entry (`cron/jay-crontab`), the script, its config
(`~/.config/joyboy-watchdog.env`), and its state file. The `joyboy-alerts`
Discord channel itself was left in place for Jay to archive/delete once the
new channels are confirmed working.


## Note: "Fleet Health" is a webhook name, not a channel

The `FLEET_HEALTH_WEBHOOK` posts under the sender name "Fleet Health" into `#service-outages` (channel ID `1549633459868401704`). There is no channel with that name.

## `#media-alerts` split (in progress)

`#media-alerts` carried ~15-80 messages/day (about 65% Sonarr/Radarr import chatter, 18% music discovery, 11% subtitles, <2% audio mismatch). `#live-tv` and `#music-discovery` are done; a `#media-activity` channel for the import chatter is still to be decided.
