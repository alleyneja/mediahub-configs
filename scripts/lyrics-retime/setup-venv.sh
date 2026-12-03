#!/bin/bash
# Build the Python environment for lyrics-retime.py on r9 (issue #91). Safe to re-run.
# Everything lives in ~/lyrics-retime/venv; models download to ~/.cache (huggingface, torch hub).
# Remove everything: rm -rf ~/lyrics-retime/venv (state.db and backup/ are the data, keep those).
set -euo pipefail
HOME_DIR="${LYRICS_RETIME_HOME:-$HOME/lyrics-retime}"
mkdir -p "$HOME_DIR"
python3 -m venv "$HOME_DIR/venv"
V="$HOME_DIR/venv/bin"
"$V/pip" install -q --upgrade pip
# whisperx pins its own torch (2.8, CUDA 12.8 wheels: works on the RTX 5070 Ti / sm_120).
# demucs 4.1 runs on that torch too. imageio-ffmpeg gives an ffmpeg binary: r9 has no system ffmpeg.
"$V/pip" install -q whisperx demucs imageio-ffmpeg
ln -sf "$("$V/python" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" "$V/ffmpeg"
"$V/python" - <<'EOF'
import torch, whisperx, demucs.api
assert torch.cuda.is_available(), "CUDA not available"
print("ok:", torch.__version__, torch.cuda.get_device_name(0))
EOF
