# Seerr: Plex Watchlist auto-request

Seerr (container `seer`, :5055) can turn a user's **Plex Watchlist** into requests
on its own. The "Plex Watchlist Sync" job runs every 3 min. It only looks at the top 20
watchlist items, and TV requests are **all seasons**.

These settings live in Seerr's own DB and `settings.json`, not in this repo. This file
records them so a rebuild can restore them.

## A user needs BOTH of these, or nothing happens

1. **Permission**: Auto-Request (`AUTO_REQUEST` = 8388608), or the movie/TV-only variants.
   Admin implies it.
2. **User setting**: *Auto-Request Movies / Series* (`watchlistSyncMovies` /
   `watchlistSyncTv`) under Users → <user> → Settings → General. Seerr has **no global
   default** for this toggle, so every new user must have it switched on by hand.
   Users can also switch it on for themselves.

The user must also have signed in to Seerr with Plex once, so that a Plex token is stored.
Without that token the job skips the user. Only the Plex account's own watchlist is read:
someone who watches through a Plex *managed/home* profile is not covered.

## Current state (2026-12-03)

| User | Permissions | Watchlist sync |
|---|---|---|
| alleyneja (1) | Admin | on |
| mafe.car (2) | 58720432 (incl. Auto-Approve) | on |
| josefalleyne (3) | 8388768 = Request + Auto-Approve + Auto-Request | on (enabled 2026-12-03) |

`defaultPermissions` = 8388640 (Request + Auto-Request), changed from 32 on 2026-12-03.
New users get Auto-Request but **not** Auto-Approve, so their watchlist requests wait
for approval until an admin grants Auto-Approve.

## Why

Josef's account is shared with family who add things to the Plex watchlist and expect
them to show up. His account had neither gate set, so nothing was ever requested.
Turning it on created 11 requests right away. Don't remove Auto-Request from these users
to "tidy up permissions": it is the whole feature.

## Verify / restore

```bash
K=$(docker exec seer cat /app/config/settings.json | python3 -c 'import json,sys;print(json.load(sys.stdin)["main"]["apiKey"])')
curl -s -H "X-Api-Key: $K" http://localhost:5055/api/v1/user/3/settings/main      # watchlistSync*
# set permission (POST, not PUT):
curl -s -X POST -H "X-Api-Key: $K" -H 'Content-Type: application/json' \
  -d '{"permissions":8388768}' http://localhost:5055/api/v1/user/3/settings/permissions
# settings/main POST overwrites username/quota fields from the body: GET it, flip the two flags, POST it all back.
# run the job now:
curl -s -X POST -H "X-Api-Key: $K" http://localhost:5055/api/v1/settings/jobs/plex-watchlist-sync/run
```
