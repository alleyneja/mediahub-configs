#!/usr/bin/env bash
# Queue one conversion until r9's GPU is genuinely free, run it through bench.sh (so the
# run is timed and resource-sampled), copy the m4b into the Audiobookshelf library and
# post the result to #media-alerts.
#
#   run_when_gpu_free.sh <label> <ebook path in container> <library dir on host> [e2a args...]
#
# Start it detached so it survives the SSH session, e.g.:
#   systemd-run --user --unit e2a-<label> --collect \
#     ~/mediahub-configs/stacks/ebook2audiobook-r9/scripts/run_when_gpu_free.sh <label> ...
#
# WHY wait instead of just running: on 2026-12-03 the lyrics re-timer held 10 GB of the
# 16 GB for 11 h; e2a died with CUDA OOM at model load (it does not wait or retry), and
# SubGen OOM'd on a Bazarr request at the same moment. "Free" = no lyrics-retime.py
# process, >= MIN_FREE_MIB VRAM free, and no Sunshine client mid-stream, for two checks
# in a row. Gives up (and says so in Discord) after MAX_WAIT_H hours.
set -uo pipefail
label=$1 ebook=$2 dest=$3; shift 3
here=$(cd "$(dirname "$0")" && pwd)
MIN_FREE_MIB=${MIN_FREE_MIB:-4096}
MAX_WAIT_H=${MAX_WAIT_H:-48}
set -a; . "$here/../ebook2audiobook.env"; set +a

notify() {  # message text
  [ "${QUIET:-0}" = 1 ] && return 0   # booksweep.py does its own reporting
  python3 -c 'import json,sys; print(json.dumps({"username": "ebook2audiobook", "content": sys.argv[1][:1900]}))' "$1" |
    curl -s -o /dev/null -w '%{http_code}\n' -H 'Content-Type: application/json' -d @- "$DISCORD_WEBHOOK_URL"
}
gpu_free() {
  pgrep -f lyrics-retime.py >/dev/null && return 1
  local free; free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)
  [ "${free:-0}" -ge "$MIN_FREE_MIB" ] || return 1
  local last; last=$(grep -E 'CLIENT (CONNECTED|DISCONNECTED)' ~/.config/sunshine/sunshine.log 2>/dev/null | tail -1)
  [[ "$last" == *"CLIENT CONNECTED"* ]] && return 1
  return 0
}

root=/srv/docker/ebook2audiobook
# COPY_ONLY=1 (set by booksweep.py after a failure that happened AFTER the audiobook was made, e.g. "Permission denied" on the library
# folder): skip the GPU wait and the ten-minute conversion and just copy the finished .m4b again. Dec 2026: Stardust was fully
# reconverted three times for one permission problem.
copy_only=0
if [ "${COPY_ONLY:-0}" = 1 ] && grep -q 'exit code: 0' "$root/bench/$label/summary.txt" 2>/dev/null \
   && [ -n "$(find "$root/audiobooks/bench/$label" -name '*.m4b' 2>/dev/null | head -1)" ]; then
  copy_only=1; waited=0; rc=0
  echo "$(date '+%F %T') $label: finished audiobook already exists; copying only"
else
echo "$(date '+%F %T') queued $label; waiting for a free GPU"
notify "ebook2audiobook: queued **$label** - it will start once the GPU is free (lyrics re-timer finished, ${MIN_FREE_MIB} MiB free, nobody streaming) and post here when done."
deadline=$(( $(date +%s) + MAX_WAIT_H * 3600 )); ok=0; queued_at=$(date +%s)
while :; do
  if gpu_free; then ok=$((ok + 1)); else ok=0; fi
  [ "$ok" -ge 2 ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    notify "ebook2audiobook: gave up on **$label** after ${MAX_WAIT_H} h - the GPU never came free. Nothing was converted."
    exit 75
  fi
  sleep 60
done
waited=$(( ($(date +%s) - queued_at) / 60 ))
echo "$(date '+%F %T') GPU free after ${waited} min; converting"

"$here/bench.sh" "$label" "$ebook" KOKORO_TTS "$@"
rc=$?
fi
summary=$(cat "$root/bench/$label/summary.txt" 2>/dev/null)
f=$(find "$root/audiobooks/bench/$label" -name '*.m4b' | head -1)
if [ $rc -ne 0 ] || [ -z "$f" ] || grep -q 'exit code: [1-9]' "$root/bench/$label/summary.txt" 2>/dev/null; then
  notify "ebook2audiobook: **$label FAILED** (waited ${waited} min for the GPU).
\`\`\`
$summary
$(tail -5 "$root/bench/$label/run.log" | cut -c1-200)
\`\`\`"
  exit 1
fi
mkdir -p "$dest" && cp "$f" "$dest/" && cmp -s "$f" "$dest/$(basename "$f")" || {
  notify "ebook2audiobook: **$label** converted but the copy into $dest failed. File is on r9 at $f"; exit 1; }
# ABS's folder watcher misses new folders (since ~Nov 2026), so ask for a library scan.
# Key: "homelab-automation" API key in ebook2audiobook.env (ABS_URL/ABS_API_KEY/ABS_LIBRARY_ID/ABS_CACERT).
scan=$(curl -s -m 30 --cacert "${ABS_CACERT:-}" -X POST -H "Authorization: Bearer ${ABS_API_KEY:-}" \
  -o /dev/null -w '%{http_code}' "${ABS_URL:-}/api/libraries/${ABS_LIBRARY_ID:-}/scan" 2>/dev/null)
if [ "$scan" = 200 ]; then
  abs_line="Audiobookshelf scan started, so it should show up in the library within a minute."
else
  abs_line="Audiobookshelf scan request failed (HTTP ${scan:-none}). Press Settings > Libraries > **Scan** yourself."
fi
notify "ebook2audiobook: **$label** is ready - $dest/$(basename "$f")
$abs_line
Waited ${waited} min for the GPU, then:
\`\`\`
$summary
\`\`\`"
echo "$(date '+%F %T') done"
