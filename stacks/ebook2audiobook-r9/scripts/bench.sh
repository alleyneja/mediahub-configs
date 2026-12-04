#!/usr/bin/env bash
# One timed, resource-sampled headless conversion. Used for the Dec 2026 engine
# bake-off (docs/ebook2audiobook.md); rerun it to re-evaluate after upgrades.
#
#   bench.sh <label> <ebook path inside container> <tts_engine> [extra e2a args...]
#   e.g. bench.sh xtts-1 /app/ebooks/si-intro.epub XTTS
#
# Writes /srv/docker/ebook2audiobook/bench/<label>/: run.log (e2a output),
# gpu.csv (1 s samples of total GPU util/VRAM + per-process VRAM), stats.csv
# (container CPU/RAM), summary.txt (wall time, output duration, realtime factor,
# peaks). The output audiobook goes to /srv/docker/ebook2audiobook/audiobooks/bench/<label>/.
#
# VRAM is attributed per process: anything already on the GPU at start (Sunshine,
# the lyrics re-timer, Plex...) is recorded as baseline and excluded from "e2a peak".
# tmp/ is cleared first so a run can't silently resume an earlier session's chunks.
set -euo pipefail
label=$1 ebook=$2 engine=$3; shift 3
root=/srv/docker/ebook2audiobook
out=$root/bench/$label
stack=$(cd "$(dirname "$0")/.." && pwd)
name=e2a-bench-$label
mkdir -p "$out" "$root/audiobooks/bench/$label"
# container-written files are root-owned: clear them from inside a container, and fail if that fails
docker run --rm -v "$root/tmp:/t" --entrypoint sh athomasson2/ebook2audiobook:v26.12.1-cu132 -c 'rm -rf /t/* /t/.[!.]* 2>/dev/null; [ -z "$(ls -A /t)" ]'

nvidia-smi --query-compute-apps=pid --format=csv,noheader | sort > "$out/baseline_pids"

sampler() {
  echo "t,gpu_util,vram_total_mib,pid,pid_vram_mib" > "$out/gpu.csv"
  echo "t,cpu_pct,mem" > "$out/stats.csv"
  while :; do
    t=$(date +%s)
    g=$(nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits | tr -d ' ')
    nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits | tr -d ' ' |
      while IFS=, read -r p m; do echo "$t,$g,$p,$m"; done >> "$out/gpu.csv"
    s=$(docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' "$name" 2>/dev/null || true)
    [ -n "$s" ] && echo "$t,$s" >> "$out/stats.csv"
    sleep 1
  done
}
sampler & spid=$!
trap 'kill $spid 2>/dev/null || true' EXIT

start=$(date +%s.%N)
set +e
docker compose -f "$stack/docker-compose.yml" run --rm -T --name "$name" ebook2audiobook \
  --headless --ebook "$ebook" --language eng --tts_engine "$engine" \
  --output_dir "/app/audiobooks/bench/$label" "$@" > "$out/run.log" 2>&1
rc=$?
set -e
end=$(date +%s.%N)
kill $spid 2>/dev/null || true

f=$(find "$root/audiobooks/bench/$label" -type f \( -name '*.m4b' -o -name '*.mp3' -o -name '*.m4a' \) | head -1)
dur=0
[ -n "$f" ] && dur=$(docker run --rm --entrypoint ffprobe -v "$f:/in:ro" athomasson2/ebook2audiobook:v26.12.1-cu132 \
  -v error -show_entries format=duration -of csv=p=0 /in)
python3 - "$out" "$start" "$end" "$dur" "$rc" "$f" <<'EOF'
import sys, csv, re
out, start, end, dur, rc, f = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4] or 0), sys.argv[5], sys.argv[6]
base = set(open(f'{out}/baseline_pids').read().split())
per_t, util = {}, []
for r in csv.DictReader(open(f'{out}/gpu.csv')):
    util.append(int(r['gpu_util']))
    if r['pid'] not in base:
        per_t[r['t']] = per_t.get(r['t'], 0) + int(r['pid_vram_mib'])
def mib(s):
    # docker stats reports a stopping container as "0B / 0B" (no K/M/G): seen on the last sample, 2026-12-03
    n, u = re.match(r'([\d.]+)\s*([KMG]?)i?B', s).groups(); return float(n) * {'': 1/2**20, 'K': 1/1024, 'M': 1, 'G': 1024}[u]
cpu, mem = [], []
for r in csv.DictReader(open(f'{out}/stats.csv')):
    cpu.append(float(r['cpu_pct'].rstrip('%'))); mem.append(mib(r['mem'].split('/')[0].strip()))
wall = end - start
lines = [f'exit code: {rc}', f'output: {f or "NONE"}',
         f'wall time: {wall:.0f} s ({wall/60:.1f} min)', f'audio produced: {dur:.0f} s ({dur/60:.1f} min)',
         f'realtime factor: {dur/wall:.2f}x (audio seconds per wall second)' if dur else 'realtime factor: n/a',
         f'e2a peak VRAM: {max(per_t.values(), default=0)} MiB (excl. baseline pids {sorted(base)})',
         f'GPU util (whole card) mean/max: {sum(util)/max(len(util),1):.0f}% / {max(util, default=0)}%',
         f'container CPU mean/max: {sum(cpu)/max(len(cpu),1):.0f}% / {max(cpu, default=0):.0f}%',
         f'container RAM peak: {max(mem, default=0)/1024:.1f} GiB']
open(f'{out}/summary.txt', 'w').write('\n'.join(lines) + '\n'); print('\n'.join(lines))
EOF
