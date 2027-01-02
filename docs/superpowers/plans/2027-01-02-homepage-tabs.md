# Homepage Tabs Implementation Plan

**Goal:** Four tabs with compact two-across tiles on phones.
**Spec:** docs/superpowers/specs/2027-01-02-homepage-tabs-design.md
**Architecture:** one service group per tab (settings.yaml `layout.<group>.tab`, `header: false`); phone rules in custom.css under max-width 767px.

## Constraints
- Tab membership exactly as in the spec. Every service and bookmark group must be in `layout`, or it shows on every tab.
- Widget blocks move unchanged. Public repo: no secrets. Live config is a copy in /srv/docker/homepage/config.

## Review focus
Lost tile or widget; group showing on every tab; long names clipped at 390px; desktop changed by phone rules; broken widgets.

## Tasks
1. services.yaml, bookmarks.yaml, settings.yaml. Check: same hrefs and widgets as before, minus Portainer and the AdGuard bookmark, plus https://192.168.0.1.
2. custom.css phone rules (grid 2 columns; hide .service-description, .service-container, glances and search widgets). Check in a temporary `homepage-preview` container on :3081 at 390px and 1920px.
3. Copy to live, recheck, remove preview, commit, push.
