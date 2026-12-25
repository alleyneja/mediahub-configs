#!/usr/bin/env bash
# add-stereo-audio.sh FILE.mkv...   (run on production; issue #97)
# Adds a stereo AAC track as the first, default audio track so any device can direct-play the sound.
# The new track is built from audio track $SRC_TRACK (default 0; audio-batch.py passes the default track) and keeps that
# track's language tag; every original track stays and none of them stays flagged default. .mp4 files stay .mp4.
# Every other track (video, original audio, subtitles) is copied unchanged. The original file is
# kept under BACKUPS until Jay says it can go. One file at a time, low priority.
#
# With PAUSE_CLEANING=1 it pauses the telenovela cleaning queue on r9 (marker file on the NAS) and waits for
# the episode r9 is cleaning to finish, so the GPU and the disks are not busy together (UPS limit).
set -uo pipefail
MARKER=/mnt/media/downloads/.pause-subremove
BACKUPS=${BACKUPS:-/mnt/media/downloads/audio-pilot/originals}
LOG=${LOG:-$HOME/logs/add-stereo-audio.log}
R9=(ssh -o BatchMode=yes -o HostKeyAlias=192.168.0.149 jay@192.168.0.22)
TITLE="Stereo AAC (compatible)"

log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
trap 'rm -f "$MARKER"' EXIT

# The pause only matters while r9 and this server share the UPS. r9 moved to a wall outlet on 2026-12-12, so it is off
# by default. If r9 goes back on the UPS, run with PAUSE_CLEANING=1.
wait_for_r9() {
  [ "${PAUSE_CLEANING:-0}" = 1 ] || return 0
  local waited=0
  touch "$MARKER"
  while "${R9[@]}" 'pgrep -f "[s]ubqueue.py" >/dev/null || docker ps --format "{{.Names}}" | grep -q "^vsr-"'; do
    [ $waited -ge 7200 ] && { log "gave up waiting for r9 after 2h"; return 1; }
    sleep 30; waited=$((waited + 30)); touch "$MARKER"
  done
}

# ffmpeg turns MKV cover art into ordinary video tracks, and cannot write art it cannot parse (the Twilight films).
# So it gets no attachments at all (0:V), and the MKV tools move them across byte for byte, fonts included.
reattach() {
  python3 - "$1" "$2" <<'PY'
import json, subprocess, sys, tempfile
src, new = sys.argv[1:]
def tool(*args):
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode > 1:                        # 1 is a warning in the MKV tools
        sys.exit(f"{args[0]}: {p.stdout[-300:]}")
    return p.stdout
def layout(f):
    j = json.loads(tool("mkvmerge", "-J", f))
    att = j.get("attachments", [])
    return (sum(t["type"] == "video" for t in j["tracks"]), [(a.get("file_name"), a.get("content_type"), a["size"]) for a in att]), att
want, att = layout(src)
if att:
    with tempfile.TemporaryDirectory() as d:
        tool("mkvextract", src, "attachments", *[f"{a['id']}:{d}/{a['id']}" for a in att])
        args = ["mkvpropedit", new]
        for a in att:
            args += ["--attachment-name", a.get("file_name") or str(a["id"]), "--attachment-mime-type", a["content_type"]]
            if a.get("description"):
                args += ["--attachment-description", a["description"]]
            args += ["--add-attachment", f"{d}/{a['id']}"]
        tool(*args)
got = layout(new)[0]
if got != want:
    sys.exit(f"video tracks and attachments changed: {want} -> {got}")
PY
}

convert() {
  local f=$1 new="$1.new" rel bk first channels src=${SRC_TRACK:-0} fmt=matroska video=0:V n i
  [[ $f == *.mp4 || $f == *.m4v ]] && { fmt=mp4; video=0:v; }
  first=$(ffprobe -v error -select_streams "a:$src" -show_entries stream=codec_name,channels -of csv=p=0 "$f") || return 1
  first=${first%,}   # ffprobe ends the line with a comma when the track carries side data
  channels=${first#*,}
  n=$(ffprobe -v error -select_streams a -show_entries stream=index -of csv=p=0 "$f" | wc -l)
  if [ "$src" = 0 ] && [ "$first" = "aac,2" ]; then log "SKIP already aac stereo first: $f"; return 0; fi
  local filt="volume=4dB,alimiter=limit=0.95"
  [ "$channels" = 6 ] && filt="pan=stereo|FL=0.6*c2+0.8*c0+0.4*c4|FR=0.6*c2+0.8*c1+0.4*c5,$filt"
  wait_for_r9 || return 1
  rm -f "$new"
  local before; before=$(stat -c %s:%Y "$f")
  local disp=(); for ((i = 1; i <= n; i++)); do disp+=(-disposition:a:$i 0); done
  # The new track copies the language of the one it was made from; without it, the subtitle checker saw two untagged tracks
  # and reported "no English audio" for every untagged file (270 Discord posts in 4 days, Dec 2026). Untagged stays untagged.
  local lang langopt=(); lang=$(ffprobe -v error -select_streams "a:$src" -show_entries stream_tags=language -of csv=p=0 "$f" | head -n1)
  [ -n "$lang" ] && [ "$lang" != und ] && langopt=(-metadata:s:a:0 "language=$lang")
  # shellcheck disable=SC2086
  if ! nice -n 19 ionice -c3 ffmpeg -v error -nostdin -y -i "$f" -map "$video" -map "0:a:$src" -map 0:a -map 0:s? -c copy \
       -c:a:0 aac -b:a:0 192k -ac:a:0 2 -filter:a:0 "$filt" -metadata:s:a:0 title="$TITLE" "${langopt[@]}" \
       -disposition:a:0 default "${disp[@]}" -f "$fmt" "$new" 2>"$new.err"; then
    # keep ffmpeg's own words: this line used to say only "FAIL ffmpeg", so the same files failed again with no way to tell why
    log "FAIL ffmpeg: $f :: $(tail -n 3 "$new.err" | tr '\n' ' ' | cut -c1-400)"; rm -f "$new" "$new.err"; return 1
  fi
  rm -f "$new.err"
  if [ "$fmt" = matroska ] && ! reattach "$f" "$new"; then rm -f "$new"; log "FAIL attachments: $f"; return 1; fi
  local d1 d2 n1 n2
  # picture, sound and subtitle tracks only: for .mp4 ffmpeg writes the chapter list as an extra "data" track
  count() { ffprobe -v error -show_entries stream=codec_type -of default=nw=1:nk=1 "$1" | grep -cE '^(video|audio|subtitle)$'; }
  d1=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f"); d2=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$new")
  n1=$(count "$f"); n2=$(count "$new")
  if [ "$n2" != $((n1 + 1)) ] || ! awk -v a="$d1" -v b="$d2" 'BEGIN{d=a-b; exit !(d<0.5 && d>-0.5)}'; then
    rm -f "$new"; log "FAIL check (streams $n1->$n2, seconds $d1->$d2): $f"; return 1
  fi
  rel=${f#/mnt/media/}; bk="$BACKUPS/$rel"
  mkdir -p "$(dirname "$bk")"
  # The original is never written to, only replaced by name, so a second name (hard link) keeps it at no cost.
  # Where a link is impossible, copy, and compare: a kill during the copy leaves a short one.
  rm -f "$bk"
  ln "$f" "$bk" 2>/dev/null || { cp -p "$f" "$bk" && cmp -s "$f" "$bk"; } || { rm -f "$new" "$bk"; log "FAIL backup: $f"; return 1; }
  [ "${PAUSE_CLEANING:-0}" = 1 ] && touch "$MARKER"
  # an *arr upgrade may have replaced the file while ffmpeg ran: never overwrite the newer one
  [ "$(stat -c %s:%Y "$f")" = "$before" ] || { rm -f "$new" "$bk"; log "FAIL source changed during conversion: $f"; return 1; }
  mv -f "$new" "$f" && log "OK $f (+$(( $(stat -c %s "$f") - $(stat -c %s "$bk") )) bytes)"
}

for f in "$@"; do convert "$f" || true; done
