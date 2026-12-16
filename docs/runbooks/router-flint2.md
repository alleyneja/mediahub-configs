# Runbook: the router (GL.iNet Flint 2, GL-MT6000)

The router since 2026-12-16 (official firmware 4.11.4). The ARRIS SBG8300 is now only the modem, in bridge mode.
History, tests and the cutover/rollback steps are in the private tracker: issue #102 and `runbooks/flint2-cutover.md` there.

| What | Where |
|---|---|
| Admin page | `http://192.168.0.1` (Jay's password) |
| SSH from i7 | `ssh -i ~/.ssh/flint2_ed25519 -o HostKeyAlias=192.168.8.1 root@192.168.0.1` |
| Modem status page | `https://192.168.100.1` (ARRIS; see `router-sbg8300.md`) |
| DNS given to clients | AdGuard `.21`, then the x51 replica `.20` |
| Port forwards | Plex TCP 32400 and Minecraft 25500-25502 to r9 `.22`; 41641 to i7 `.21` |
| Settings backup | nightly, `rebuild-collect.py` -> `flint.tar.gz`, off site with the rest |
| Reboot watch | `scripts/flint-watch.sh`, hourly, posts to Fleet Health |

- UPnP is off. Speed limiting (SQM) is off: it cut download from about 777 to 518 Mbps for little latency gain.
  It also only works with hardware acceleration off.
- Change settings only with Jay's OK: every device in the house depends on this box.
