#!/bin/bash
# Hourly reboot watch for the router (GL.iNet Flint 2) during and after its return window
# (mediahub-issues #102). Read-only: it reads the uptime over SSH. A change in boot time is logged and
# posted to the fleet health Discord channel, including reboots that were done on purpose.
set -uo pipefail
HERE="$(dirname "$(readlink -f "$0")")"
DIR="$HOME/logs/flint-watch"; LOG="$DIR/flint-watch.log"; STATE="$DIR/boot-epoch"
mkdir -p "$DIR"
[ -f "$HERE/fleet-healthcheck.env" ] && . "$HERE/fleet-healthcheck.env"

post() {
    [ -n "${FLEET_HEALTH_WEBHOOK:-}" ] || { echo "$(date '+%F %T') no webhook, not posted" >> "$LOG"; return 1; }
    python3 -c 'import json,sys; print(json.dumps({"content": sys.argv[1]}))' "$1" |
        curl -sf -m 10 -H 'Content-Type: application/json' -d @- "$FLEET_HEALTH_WEBHOOK" >/dev/null
}
[ "${1:-}" = --test ] && { post "Test from flint-watch: router reboot alerts will arrive here." && echo posted; exit; }

up=$(ssh -n -o BatchMode=yes -o ConnectTimeout=15 -o HostKeyAlias=192.168.8.1 -i "$HOME/.ssh/flint2_ed25519" \
    root@192.168.0.1 'cut -d. -f1 /proc/uptime' 2>/dev/null)
if ! [[ "$up" =~ ^[0-9]+$ ]]; then echo "$(date '+%F %T') unreachable" >> "$LOG"; exit 1; fi
boot=$(( $(date +%s) - up ))
last=$(cat "$STATE" 2>/dev/null)
echo "$boot" > "$STATE"
echo "$(date '+%F %T') up ${up}s" >> "$LOG"
if [ -n "$last" ] && (( boot - last > 180 )); then
    msg="Flint router restarted around $(date -d "@$boot" '+%a %b %-d %H:%M'). If nobody did that on purpose, note it on mediahub-issues #102."
    echo "$(date '+%F %T') REBOOT $msg" >> "$LOG"
    post "$msg"
fi
