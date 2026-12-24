# openGym

Self-hosted gym & body-weight tracker. Multi-user, passkey auth, per-user isolated data.

- **URL:** https://gym.lan (tailnet + Caddy internal CA — see docs/opengym-gym-lan-passkeys.md)
- **Image:** upstream registry images `ghcr.io/duartesantos8/opengym-{api,web}:latest` (v1.4.7 on Dec 24 2026); WUD tracks them
- **Data:** `/srv/docker/opengym/data` — **back this up**, it holds every passkey

## No SSO — and it doesn't need it

There is no OIDC/OAuth/SAML/header-auth anywhere in the codebase. Authentik cannot
front this in any useful way: forward-auth would just mean logging in twice, with no
identity mapping between Authentik and openGym profiles.

Multi-user is native and sufficient: isolated per-user data, `INVITE_ONLY` gating,
`ADMIN_UIDS` for the admin dashboard, and session revocation via `POST /api/logout/all`.

Real SSO would mean forking the 554-line backend to swap the WebAuthn routes for an
OIDC code flow. Note the AGPL-3.0: a modified version served to others obligates
publishing the source.

## Provenance (changed Dec 24 2026, issue #109)

Until Dec 24 2026 this was built from a pinned checkout (`c42ba6b`) of a re-upload,
because upstream `github.com/DuarteSantos8/openGym` looked deleted and its images could not
be pulled anonymously. Upstream is live again (AGPL-3.0) and the images pull without
login, so the stack now runs them directly and WUD tracks them like every other stack.
The old build-from-source compose is in git history (and `~/opengym-compose.old-2026-12-24.yml`).

The old checkout shipped a committed `data/` directory with a live session-signing
secret. The upstream security doc says the key is now generated on first run
(`data/secret`), and a fresh start did generate its own. Still worth a glance after any
fresh install: `data/secret` should not be `1ba7c4c51338dda8`.

The upgrade was tested on a copy of the live data first (same 2 users, `db.json`
unchanged, no errors), then switched live. A backup from before the switch is
`~/opengym-data-backup-2026-12-24.tgz` (mode 600, contains the signing key).

The exercise media (6,554 stills and clips) is inside the web image now, so the old
`media` init container and the `src/media` volume mounts are gone. `/srv/docker/opengym/src`
is no longer used and can be deleted once the new setup has proven itself.

## Mobile app pairing

The App Store app (*openGym: Workout Tracker*, by the project's developer) pairs with a
server: Settings > Account > "Pair the mobile app" on the website (confirm with a
passkey), then enter the server address and the 5-minute code in the app. The phone then
holds a token (SESSION_DAYS, default 90). Needs the phone on the tailnet and trusting the
Caddy root CA; not yet confirmed that the app accepts it.

## Served by Caddy at gym.lan

Moved off `tailscale serve` on 2026-08-23. Caddy serves it with `tls internal` like every
other `.lan` host, so its certificate renews in the same closed loop as the rest of the
stack — Caddy is both issuer and renewer, and the leaf certs rotate every 12 hours
unattended.

The trade: passkeys need a cert the *device* trusts, so **every device must install and
trust the Caddy root CA** (`/srv/docker/caddy/caddy-root.crt`, valid to 2036-01-19), and
the failure mode when it hasn't is silent. Jay's and Maria's phones already trust it.

`reverse_proxy opengym-web:80` over `mediahub_internal` — Caddy is on that network only,
which is why `opengym-web` joins it. The `127.0.0.1:8085` publish is kept for host-side
debugging, not as a front door. `gym.lan` resolves to `100.104.43.6` (Tailscale), so the
tailnet is still the outer gate.

**Read `docs/opengym-gym-lan-passkeys.md` before changing any of this.** Passkeys are the
only sign-in and `RP_ID` is effectively permanent. (The "one passkey forever" limit was
true of the old build; upstream now allows several per account, see the doc's update note.)

## RP_ID is permanent; ORIGIN is not

`RP_ID` binds every passkey, and because there is no add-a-device endpoint, changing it
forces everyone into brand-new accounts and abandons their history. `ORIGIN` is only
checked at assertion time and can change freely.

## First-run setup

1. Register your profile at the URL above.
2. Read your id: `sudo python3 -c "import json;print([u['id'] for u in json.load(open('/srv/docker/opengym/data/db.json'))['users']])"`
3. Put it in `ADMIN_UIDS` in `.env`, then `docker compose up -d api`.

**Signup is intentionally left open.** Maria (and anyone else Jay wants) registers
directly — no invite code. The gate is the tailnet plus the Caddy root CA, both of which
are required just to load the page, and that is a stronger barrier than an invite code.
This matches how Vaultwarden is run here. `INVITE_ONLY=1` is available if that ever
changes.

## Backup

    tar czf opengym-$(date +%F).tar.gz -C /srv/docker/opengym data
