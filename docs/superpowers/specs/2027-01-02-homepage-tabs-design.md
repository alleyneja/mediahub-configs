# Homepage: tabs with compact tiles (small change, approved by Jay 2027-01-02)

Why: Jay mostly uses Homepage to launch apps; on a phone it is about six screens long.
Goals: short views, quick launching. Non-goals: new dashboard app, new look.
Constraint: stay inside Homepage. Snapshot: git tag homepage-before-redesign and
~/backups/homepage-snapshot-2027-01-02 (see RESTORE.md there).

## Approaches
- A. Tabs, compact tiles. Short views; other tabs are one extra tap. PICKED by Jay.
- B. Favourites on top, rest collapsed. One-tap favourites; rest needs digging.
- C. Different dashboard app. More freedom; widgets and styling redone. Rejected.

## Design (approved)
Tabs:
- Watch & Read: Plex, Seerr, Aurral, Audiobookshelf, Kavita, Calibre-Web
- Manage: Sonarr, Radarr, Lidarr, Bazarr, Prowlarr, SABnzbd, qBittorrent, Threadfin,
  both Bookshelfs, Suwayomi, MeTube, ebook2audiobook
- Server: current Infrastructure minus Portainer, plus Authentik, GL-MT6000
  (https://192.168.0.1), Tailscale Admin, GitHub, DockerHub
- Home: Immich, Nextcloud, Vaultwarden, Stirling PDF, Mealie, openGym, FreeLingo, Wardrowbe

Phone: two tiles across, icon and name only (no descriptions or live numbers);
header stats and the three search bars hidden.
Desktop: descriptions, numbers, stats and search bars stay.
Removed: Portainer tile and its bookmark, duplicate AdGuard bookmark.
Not included: removing the Portainer container; Arris link (no reachable address yet).
Left to builder: exact CSS and tile sizes. Verify at phone and desktop width, and on Jay's phone.
