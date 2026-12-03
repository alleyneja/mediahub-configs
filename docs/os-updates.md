# OS updates & reboots: decision record (2026-09-25)

## Why this exists
Early on, the fleet went about 3 months without updates. The fix at the time was a root cron on production:
`0 3 * * 0,3 apt update && apt upgrade -y && reboot`. It rebooted twice a week whether or not anything needed it,
and nothing checked the machine afterwards. On Wed 2026-09-23 03:04 that reboot brought Threadfin back with **no
Docker network attached**, and Plex Live TV was dead for about 2.5 days. Uptime Kuma posted "down", but no one saw it.
Meanwhile r9 and staging never rebooted at all. Staging had a kernel update sitting there waiting on a reboot.

What already worked: Ubuntu's `unattended-upgrades` installs **security** updates daily on all three machines (no reboot).

## Requirements (Jay, 2026-09-25)
**Must do**
1. Security updates get installed *and actually take effect*.
2. A machine reboots only when an update requires it, inside an overnight window.
3. After any reboot the machine checks itself, auto-fixes known-safe problems, and reports to Discord.
4. Cover all three machines: production, r9 and staging. Staging is **not** being retired; it's the AdGuard replica and future cameras.

**Must not**
- Interrupt someone watching Plex, streaming a game over Sunshine/Moonlight, or playing on a Minecraft server (r9).
- Take two machines down the same night.
- Break things silently.

**Allowed**: non-security OS updates may install automatically.

## Options considered
| Option | Verdict |
|---|---|
| Keep the twice-weekly upgrade+reboot cron | Rejected: reboots without need, no post-reboot check (Threadfin), only covers production |
| Fully manual | Rejected: this is how the 3-month gap happened |
| A container that updates the host | Rejected: a container can't safely patch the machine it runs on |
| Canonical Landscape | Rejected: too heavy for 3 machines |
| **unattended-upgrades (daily) + per-machine maintenance window that reboots only if required and nobody is watching + post-boot health check + Ubuntu Pro Livepatch** | **Chosen** |

## Design
- **A. Updates, daily and automatic:** `unattended-upgrades` widened from security-only to all regular Ubuntu updates
  (`system/52fleet-unattended-upgrades` -> `/etc/apt/apt.conf.d/`). **Docker is excluded.** A Docker upgrade restarts
  every container, which could cut off a Plex stream mid-morning, so it's applied only in the maintenance window.
  Production's `needrestart` already never restarts Docker; r9 and staging don't have needrestart.
- **A2. NVIDIA driver packages are `apt-mark hold` on all three machines and never update automatically, not even
  in the window** (changed during the build, 2026-09-25). Ubuntu retires driver branches by turning the old
  branch's packages into transitional ones that pull in the next branch: staging's "535 security update" would have
  half-installed 580. The window posts held driver updates to Discord for a deliberate upgrade, same rule as containers.
  Other holds (e.g. `sunshine` on production) are respected.
- **B. Ubuntu Pro (free, up to 5 personal machines):** Livepatch applies most kernel security fixes without a reboot,
  and ESM extends security coverage. It needs Jay's token. It changes nothing about the desktop or UX.
- **C. Maintenance windows, one night per machine:** production Tue, r9 Thu, staging Sat, 02:00-05:00. Reboot only if
  `/var/run/reboot-required` exists or Docker/NVIDIA updates are pending, **and** nobody is streaming on Plex
  (production counts too: Live TV and the prod-internal media branch come from it). If someone is watching, it
  retries every 30 min until the window closes, then waits a week.
  **GPU guard (2026-11-14):** because the driver is held (A2), a new kernel can install without matching nvidia
  modules; on r9 (prebuilt `linux-modules-nvidia-*`) the new kernel's module package needs the *newer* held driver, and
  GRUB boots the newest kernel, so the reboot would come up with no GPU. Found when r9 had kernel 43 installed and only
  kernel 38 had `nvidia.ko`. Before rebooting, the window now checks the newest `/boot/vmlinuz-*` has an `nvidia.ko`
  under `/lib/modules`; if not it skips the reboot, logs `NOT rebooting`, and posts one Discord warning per window.
  Fix is a deliberate driver upgrade (unhold, install the new driver + `linux-modules-nvidia-*-<kver>`, re-hold,
  verify modinfo version), after which the next window reboots normally. `--dry-run` prints `gpu_boot=[...]`.
- **D. Health check:** `scripts/fleet-healthcheck.sh` runs after every boot (`systemd/fleet-healthcheck.service`,
  3 min delay) and every 30 min (cron `4,34`). It checks the required mounts (plus the D12 `lookupcache=none` fix),
  containers that were running before a reboot, containers running with no network, crash loops/unhealthy
  containers, AdGuard DNS, per-host endpoints, and the Plex Live TV tuner. Auto-fixes only these: mount a missing fstab
  mount, start a container that was running before the reboot, recreate a container with no network. Containers
  stopped on purpose are never touched (it compares against a snapshot of what was actually running). It posts to
  Discord `#service-outages` as "Fleet Health": always after boot, otherwise only when the problem set changes.
  Tested 2026-09-25 with a throwaway container: network loss -> recreated; missing after a simulated reboot -> started;
  deliberately stopped -> left alone.
- **E.** The twice-weekly cron is removed once C is live.
- **F. Service restarts from the daily updates (added 2026-09-26, alleyneja/mediahub-issues#53):** a daily run is
  "no reboot" but not "no disruption". On production `needrestart` restarts every service using an updated library.
  On 2026-09-26 07:00 a libaudit update restarted tailscaled (dropping all Tailscale SSH sessions) and, twice, the
  Sunshine display stack, with no Discord message. Two changes:
  - **Hold:** `system/needrestart-50-fleet-defer.conf` -> `/etc/needrestart/conf.d/50-fleet-defer.conf` (production
    only, the only machine with needrestart) keeps `tailscaled`, `xorg-headless`, `openbox-headless` and `sunshine`
    out of the daily restarts. Xorg is included because `sunshine` `Requires=` it: restarting Xorg alone drops the
    stream. `maintenance-window.sh` restarts whichever of them needrestart still lists, on window nights with no
    reboot, after the same Plex check. Their old library stays loaded for up to a week; for a security fix in
    something tailscaled uses, restart it by hand.
  - **Report:** `scripts/update-restart-report.sh`, run from `system/apt-daily-upgrade-restart-report.conf` ->
    `/etc/systemd/system/apt-daily-upgrade.service.d/50-restart-report.conf` (all three machines), posts to
    Discord as Fleet Health after each daily run: services restarted, a warning if tailscaled or the Sunshine stack
    restarted, and what's waiting for the window. Silent when nothing restarted and the waiting list hasn't grown.
  - Challenge (light): the strongest case against the hold is that it leaves a vulnerable library loaded in the
    service that faces the network (tailscaled) for up to a week. Accepted: NIST SP 800-40r4 allows scheduled
    maintenance for routine updates, Tailscale's own package updates aren't affected (its repo isn't in
    Allowed-Origins), and the report shows what's waiting. What if it fails? If the hold doesn't work, the report
    posts "tailscaled restarted" the same morning. If the report breaks, it fails silently (`-` prefix, log at
    `~/logs/update-restart-report.log`); the next restart that goes unreported would show it.

## Risks accepted
- Regular (non-security) updates occasionally misbehave. This is rare on LTS, and the health check reports within minutes.
- Kernel fixes may wait up to a week for the window; Livepatch covers most of that gap.
- The health check itself can be wrong, so it only auto-fixes a short list of safe cases and reports everything else.

## Status
- [x] D. Health check live on all three machines (2026-09-25)
- [x] C. Maintenance windows: `scripts/maintenance-window.sh`, root cron `0,30 2-4 * * <dow>` (prod Tue=2, r9 Thu=4,
      staging Sat=6). Dry-run tested on all three (`--dry-run`); production and r9 correctly deferred while a Plex stream
      was active. First real runs: staging Sat 2026-09-26, production Tue 09-29, r9 Thu 10-01.
- [x] A. unattended-upgrades widened, Docker/NVIDIA excluded (verified via `unattended-upgrade --dry-run` log)
- [x] A2. NVIDIA driver packages held on all three machines
- [x] B. Ubuntu Pro attached on all three (2026-09-25, free personal subscription): esm-apps, esm-infra, Livepatch running on a supported kernel. Token in gitignored `scripts/ubuntu-pro.env` on each machine
- [x] E. Old `apt upgrade && reboot` cron removed from production (2026-09-25)
- [x] F. needrestart hold (production) + daily restart report (all three), 2026-09-26, #53. Needs a real daily run to
      confirm end to end
- [x] G. "Nobody is using it" check extended to Sunshine/Moonlight (`/serverinfo` state) and Minecraft players (Java
      Server List Ping + Bedrock RakNet ping), 2026-10-24, #42: `scripts/session-activity.py`, used by
      `maintenance-window.sh` for every Plex-checked deferral. Untested against a real player/stream (parsers verified
      against fake servers); the first time it defers for real will show in `~/logs/maintenance-window.log`.
- [x] H. Last call (2026-12-02): new root cron `0 5 * * <dow>` on production and r9. At 05:00, if Plex streams are the
      only thing in use, `scripts/plex-end-sessions.py` (on r9; Plex Pass terminate API) ends each session with the
      message "Server maintenance: Plex will be back in about 5 minutes", and the reboot or held-back restarts go ahead.
      Game streams, Minecraft players or an unreadable Plex still defer to next week. Why: a Fire TV keeps streaming
      with the TV off, and an abandoned overnight Live TV stream deferred production's reboot on Nov 24 and Dec 1.
      `livetv-cushion` joined the needrestart hold: a libexpat update restarted it mid-stream on 2026-12-01 06:20.
      Tested 2026-12-02 on real Live TV sessions: the Fire TV app shows the message (as "alleyneja asked to stop your
      playback from this server: ..."), but Plex Web in Chrome shows only "This live TV session has ended".
      Test with `sudo env MW_LAST_CALL=0000 MW_ACTIVITY="Plex streams: 1" maintenance-window.sh --dry-run`.
