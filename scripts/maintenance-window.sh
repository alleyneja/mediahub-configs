#!/bin/bash
# Per-machine maintenance window (docs/os-updates.md, section C). Run from ROOT's crontab every 30 min inside the
# machine's window (production Tue, r9 Thu, staging Sat, 02:00-05:00):
#   0,30 2-4 * * <dow> /path/maintenance-window.sh
#   0 5 * * <dow>      /path/maintenance-window.sh     (the last call, below)
# Each run: if this machine already rebooted in tonight's window, do nothing. Otherwise apply ALL pending updates
# (including Docker and the NVIDIA driver, which the daily unattended-upgrades deliberately skips) and reboot ONLY if
# a reboot is required - and only if nobody is streaming on Plex, streaming a game over Sunshine/Moonlight, or playing
# Minecraft on this machine (session-activity.py). If someone is, try again next half hour.
# LAST CALL (05:00 run): if Plex streams are the only thing in the way, each viewer's Plex app is sent a "back in a few
# minutes" message, the sessions are ended, and the reboot goes ahead. Why (Dec 2): a Fire TV keeps streaming with the
# TV switched off, so an abandoned overnight Live TV stream deferred production's reboot two weeks running. A game
# stream or Minecraft player still defers it to next week, as does Plex not answering.
# apt-mark holds (e.g. sunshine on production) are respected by apt.
# After the reboot, fleet-healthcheck.service verifies the machine and reports to Discord.
set -u
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG=/home/jay/logs/maintenance-window.log
STATE=/home/jay/logs/fleet-health/maintenance-last-reboot   # date (YYYY-MM-DD) of last window reboot
HOST="$(hostname)"; TODAY="$(date +%F)"; TS="$(date '+%F %T %Z')"
# shellcheck disable=SC1090
[ -f "$SCRIPT_DIR/fleet-healthcheck.env" ] && . "$SCRIPT_DIR/fleet-healthcheck.env"
log(){ echo "$TS host=$HOST $*" >> "$LOG"; }
post(){ [ -n "${FLEET_HEALTH_WEBHOOK:-}" ] || return 0
  python3 -c 'import json,sys; print(json.dumps({"username":"Fleet Health","content":sys.argv[1][:1900]}))' "$1" \
    | curl -s -m 10 -H 'Content-Type: application/json' -d @- "$FLEET_HEALTH_WEBHOOK" >/dev/null; }

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ "$(cat "$STATE" 2>/dev/null)" = "$TODAY" ] && exit 0      # already rebooted in tonight's window

# --- is anyone watching Plex? (production and r9 only: Plex runs on r9 and depends on production for Live TV and the
#     prod-internal media branch; staging reboots don't touch Plex). Prints a count, or "unknown".
plex_streams(){
  local q='T=$(sudo -n grep -o "PlexOnlineToken=\"[^\"]*\"" "/srv/docker/plex/Library/Application Support/Plex Media Server/Preferences.xml" | cut -d\" -f2); curl -s -m 10 -H "Accept: application/json" "http://127.0.0.1:32400/status/sessions?X-Plex-Token=$T" | python3 -c "import json,sys; print(json.load(sys.stdin)[\"MediaContainer\"].get(\"size\",0))"'
  local n
  if [ "$HOST" = mediahub-r9 ]; then n=$(sudo -u jay bash -c "$q" 2>/dev/null)
  else n=$(sudo -u jay ssh -o BatchMode=yes -o ConnectTimeout=5 jay@192.168.0.22 "$q" 2>/dev/null); fi
  if [[ "$n" =~ ^[0-9]+$ ]]; then echo "$n"
  elif [ "$HOST" != mediahub-r9 ] && ! ping -c1 -W2 192.168.0.22 >/dev/null 2>&1; then echo 0   # r9 down: nobody can be watching
  else echo unknown; fi
}

# --- anyone using THIS machine for something a reboot interrupts? Sunshine/Moonlight stream or Minecraft players on
#     r9 (#42). Prints nothing when idle, else a reason ("... unknown" when a service answers but can't be read).
session_extras(){ python3 -I "$SCRIPT_DIR/session-activity.py" 2>/dev/null || true; }
# Plex streams plus the above, in one value: "0" when everyone is idle, otherwise what is going on.
activity(){
  local p x out=""
  [ -n "${MW_ACTIVITY:-}" ] && { echo "$MW_ACTIVITY"; return; }   # tests only, with --dry-run
  p=$(plex_streams); x=$(session_extras)
  if [ "$p" = unknown ]; then out="Plex unknown"; elif [ "$p" != 0 ]; then out="Plex streams: $p"; fi
  [ -n "$x" ] && out="${out:+$out; }$x"
  echo "${out:-0}"
}

# --- last call: end every Plex session with a message the viewer sees (Plex Pass: /status/sessions/terminate) --------
LAST_CALL=0; [ "$(date +%H%M)" -ge "${MW_LAST_CALL:-0500}" ] && LAST_CALL=1
PLEX_MSG="Server maintenance: Plex will be back in about 5 minutes. Sorry for the interruption!"
plex_boot(){   # scripts/plex-end-sessions.py runs where Plex is (r9)
  local cmd="python3 -I /home/jay/mediahub-configs/scripts/plex-end-sessions.py $(printf %q "$PLEX_MSG")"
  if [ "$HOST" = mediahub-r9 ]; then sudo -u jay bash -c "$cmd" 2>&1
  else sudo -u jay ssh -o BatchMode=yes -o ConnectTimeout=5 jay@192.168.0.22 "$cmd" 2>&1; fi
}
# Called with the current activity. Returns 0 if the way is now clear: it is the last call and Plex streams were the
# only activity, so those sessions were ended. Otherwise returns 1 (caller defers).
last_call_clears(){
  local s="$1" out
  [ "$LAST_CALL" = 1 ] || return 1
  [[ "$s" =~ ^Plex\ streams:\ [0-9]+$ ]] || return 1        # only Plex, and Plex answered
  out=$(plex_boot)
  log "last call: ending Plex sessions ($s) before maintenance: ${out//$'\n'/; }"
  post "⏰ **$HOST** maintenance last call: ended Plex sessions so the window's work can run. Viewers saw: _${PLEX_MSG}_
\`\`\`
${out:-no sessions listed}
\`\`\`"
  sleep 20
  return 0
}

DRY=0; [ "${1:-}" = --dry-run ] && DRY=1
export DEBIAN_FRONTEND=noninteractive

# --- will the machine still have its GPU after the reboot? ---------------------------------------------------------
# GRUB boots the NEWEST installed kernel. The NVIDIA packages are held (below), so a new kernel can land without
# matching nvidia modules: on r9 (prebuilt linux-modules-nvidia-*, not DKMS) the new kernel's module package needs the
# NEWER held driver. Rebooting then brings the machine up with no GPU (no Plex HW transcode, Sunshine or display).
# Found 2026-11-14: kernel 43 installed, only 38 had nvidia.ko. Prints nothing when fine (or no NVIDIA here), else why not.
# MW_BOOT_KERNEL overrides the kernel to check (testing only).
gpu_boot_problem(){
  [ "${#nv_pkgs[@]}" -gt 0 ] || return 0                       # no NVIDIA driver installed on this machine
  local k="${MW_BOOT_KERNEL:-$(ls /boot/vmlinuz-* 2>/dev/null | sed 's#.*/vmlinuz-##' | sort -V | tail -1)}"
  [ -n "$k" ] || { echo "cannot determine the kernel GRUB will boot"; return 0; }
  [ -n "$(find "/lib/modules/$k" -name 'nvidia.ko*' 2>/dev/null | head -1)" ] && return 0
  if [ -n "${nv_pending:-}" ]; then echo "newest kernel $k has no nvidia.ko; held driver needs a deliberate upgrade: $nv_pending"
  else echo "newest kernel $k has no nvidia.ko (module build/install problem?)"; fi
}
apt-get update -qq >/dev/null 2>&1
# NVIDIA driver packages are held and NEVER upgraded automatically: Ubuntu retires driver branches by turning the old
# branch's packages into transitional ones that pull in the next branch (seen 2026-09-25: 535 -> 580 on staging), so an
# "update" can be a partial driver switch. Pending driver updates are reported for a deliberate upgrade instead.
NV_RE='^(nvidia-(driver|dkms|kernel-common|kernel-source|utils|compute-utils|firmware|headless)-[0-9]|libnvidia-(cfg1|common|compute|decode|encode|extra|fbc1|gl)-[0-9]|xserver-xorg-video-nvidia-[0-9])'
mapfile -t nv_pkgs < <(dpkg-query -W -f '${Package} ${db:Status-Abbrev}\n' 2>/dev/null | awk '$2 ~ /^[ih]i/ {print $1}' | grep -E "$NV_RE")
[ "$DRY" = 0 ] && [ "${#nv_pkgs[@]}" -gt 0 ] && apt-mark hold "${nv_pkgs[@]}" >/dev/null 2>&1
nv_pending=$(apt list --upgradable 2>/dev/null | cut -d/ -f1 | grep -E "$NV_RE" | tr '\n' ' ')
pending=$(apt-get -s upgrade --with-new-pkgs 2>/dev/null | awk '/^Inst /{print $2}' | grep -vE "$NV_RE|^(nvidia|libnvidia)-.*-[0-9]{3}$" | tr '\n' ' ')
reboot_needed=0; [ -f /var/run/reboot-required ] && reboot_needed=1
# a kernel, Docker or NVIDIA update in the pending set will need a restart of the machine or of every container
echo "$pending" | grep -qE '(^| )(linux-image|linux-modules|docker-ce|containerd\.io|nvidia-container)' && reboot_needed=1
why="$(tr '\n' ' ' 2>/dev/null < /var/run/reboot-required.pkgs)$(echo "$pending" | grep -oE '(^| )(linux-image[^ ]*|docker-ce|containerd\.io|nvidia-driver[^ ]*)' | tr -d '\n')"

if [ -n "$nv_pending" ] && [ "$DRY" = 0 ] && [ "$(date +%H)" = 02 ] && [ "$(date +%M)" -lt 15 ]; then
  log "NVIDIA driver updates held for deliberate upgrade: $nv_pending"
  post "🟡 **$HOST**: NVIDIA driver updates are available but held on purpose (they can switch driver branches). Upgrade deliberately: $nv_pending"
fi

# --- nobody may be watching before ANYTHING disruptive (a Docker upgrade alone restarts every container) ---------
if [ "$reboot_needed" = 1 ]; then
  case "$HOST" in
    mediahub-production|mediahub-i7|mediahub-r9)
      s=$(activity)
      if [ "$s" != 0 ] && [ "$DRY" = 1 ]; then
        echo "DRY: in use ($s); last_call=$LAST_CALL -> would $( [ "$LAST_CALL" = 1 ] && [[ "$s" =~ ^Plex\ streams:\ [0-9]+$ ]] && echo "end the Plex sessions and reboot" || echo defer)"; exit 0
      fi
      if [ "$s" != 0 ] && ! last_call_clears "$s"; then
        log "reboot needed ($why) but machine is in use ($s) - deferring"
        [ "$LAST_CALL" = 1 ] && post "⏸️ **$HOST** needs a reboot ($why) but was in use all window ($s) - deferred to next week. Reboot by hand if convenient."
        exit 0
      fi ;;
  esac
fi
# --- services needrestart holds back from the daily updates (system/needrestart-50-fleet-defer.conf, production only;
#     keep the two lists in sync). A reboot restarts them anyway; otherwise they're restarted below. #53
DEFERRED_RE='^(tailscaled|xorg-headless|openbox-headless|sunshine|livetv-cushion)\.service$'
deferred_waiting(){ command -v needrestart >/dev/null 2>&1 || return 0
  needrestart -b -r l 2>/dev/null | sed -n 's/^NEEDRESTART-SVC: //p' | grep -E "$DEFERRED_RE"; }

if [ "$DRY" = 1 ]; then
  echo "DRY: held-nvidia-updates=[${nv_pending:-none}] pending=[${pending:-none}] reboot_needed=$reboot_needed why=[${why}] deferred_restarts=[$(deferred_waiting | tr '\n' ' ')] gpu_boot=[$(gpu_boot_problem)] activity=$( { [ "$HOST" = mediahub-staging ] || [ "$HOST" = mediahub-x51 ]; } && echo n/a || activity)"; exit 0
fi

# --- apply updates (only packages that don't need a restart are handled here when no reboot is due) ---------------
if [ -n "$pending" ]; then
  log "upgrading: $pending"
  if ! apt-get -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold upgrade --with-new-pkgs >> "$LOG" 2>&1; then
    log "ERROR: apt upgrade failed"; post "❌ **$HOST** maintenance window: package upgrade FAILED - see $LOG"; exit 1
  fi
fi
if [ "$reboot_needed" = 0 ] && [ -f /var/run/reboot-required ]; then
  # an ordinary update turned out to need a reboot: the Plex check hasn't run yet, so run it now
  reboot_needed=1; why="$(tr '\n' ' ' 2>/dev/null < /var/run/reboot-required.pkgs)"
  case "$HOST" in mediahub-production|mediahub-i7|mediahub-r9)
    s=$(activity); [ "$s" != 0 ] && ! last_call_clears "$s" && { log "updates applied; reboot now required ($why) but machine is in use ($s) - deferring"; exit 0; } ;;
  esac
fi
if [ "$reboot_needed" = 0 ]; then
  [ -n "$pending" ] && log "updates applied, no reboot required"
  # xorg-headless first: sunshine Requires= it and openbox is PartOf= it, so they follow its restart
  mapfile -t svc < <(deferred_waiting | sort -r)
  if [ "${#svc[@]}" -gt 0 ]; then
    # restarting tailscaled blips the tailnet path remote Plex viewers may be using: same "nobody watching" rule
    s=$(activity)
    if [ "$s" != 0 ] && ! last_call_clears "$s"; then log "deferred restarts waiting (${svc[*]}) but machine is in use ($s) - retrying next run"; exit 0; fi
    log "restarting services held back from daily updates: ${svc[*]}"
    if systemctl restart "${svc[@]}"; then
      post "🔁 **$HOST** maintenance window: restarted services held back from the daily updates: \`${svc[*]}\`"
    else
      post "❌ **$HOST** maintenance window: restarting held-back services FAILED (${svc[*]}) - check \`systemctl status\`"
    fi
  fi
  exit 0
fi
gpu_problem=$(gpu_boot_problem)
if [ -n "$gpu_problem" ]; then
  # Do NOT reboot into a kernel without the GPU driver. Updates are already applied; the machine keeps running the old
  # kernel (Livepatch covers security fixes). Needs a deliberate NVIDIA upgrade, then the next window reboots normally.
  log "NOT rebooting: $gpu_problem"
  [ "$(date +%H)" = 02 ] && [ "$(date +%M)" -lt 15 ] && post "🛑 **$HOST** needs a reboot ($why) but it was SKIPPED: $gpu_problem. Rebooting would leave the machine without its GPU. Upgrade the held NVIDIA packages deliberately (see gotcha_r9_nvidia_hold_kernel_module_mismatch), then reboot."
  exit 0
fi
log "rebooting: required by $why"
echo "$TODAY" > "$STATE"
post "🔄 **$HOST** maintenance window: rebooting (required by: ${why:-kernel/system update}). Health report follows in ~4 min."
sleep 5
systemctl reboot
