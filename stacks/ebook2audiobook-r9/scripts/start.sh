#!/usr/bin/env bash
# Container entrypoint: set our defaults in e2a's config, then start e2a as upstream does.
#
# e2a exposes none of these as settings, and its UI defaults are wrong for this box:
#   - device defaults to CPU (lib/conf.py) even with a GPU present: ~5-30x slower runs
#   - engine defaults to XTTS (lib/conf_models.py); the Dec 2026 bake-off picked Kokoro
#     (docs/ebook2audiobook.md: faster, ~4x fewer word errors, no hallucinated phrases)
#   - Kokoro's English voice is hardcoded to af_heart / en-us; Jay and Maria chose am_eric (was bm_george, a
#     British voice, which wanted en-gb); American voices use en-us
# Edits are re-applied on every start (the container layer is disposable) and FAIL LOUDLY
# if upstream code moved: a silent miss would quietly bring back CPU/XTTS defaults.
set -euo pipefail
VOICE=${KOKORO_VOICE_ENG:-am_eric}
LANG_CODE=${KOKORO_LANG_ENG:-en-us}

patch() {  # file, sed expression, grep pattern proving the result
  sed -i "$2" "$1"
  grep -qE "$3" "$1" || { echo "start.sh: patch failed in $1 ($3) - upstream changed, update scripts/start.sh" >&2; exit 1; }
}
patch /app/lib/conf.py "s/^default_device = devices\['CPU'\]\['proc'\]/default_device = devices['CUDA']['proc']/" \
  "^default_device = devices\['CUDA'\]"
patch /app/lib/conf_models.py "s/^default_tts_engine = TTS_ENGINES\['XTTS'\]/default_tts_engine = TTS_ENGINES['KOKORO_TTS']/" \
  "^default_tts_engine = TTS_ENGINES\['KOKORO_TTS'\]"
patch /app/lib/conf_models.py "/TTS_ENGINES\['KOKORO_TTS'\]: {\"family\"/{s/\"eng\": \"en-[a-z]*\"/\"eng\": \"$LANG_CODE\"/; s/\"eng\": \"[a-z]*_[a-z]*\"/\"eng\": \"$VOICE\"/}" \
  "KOKORO_TTS'\]: \{\"family\".*\"eng\": \"$LANG_CODE\".*\"eng\": \"$VOICE\""
echo "start.sh: defaults set (CUDA, Kokoro, $VOICE/$LANG_CODE)"
exec bash ebook2audiobook.command --script_mode full_docker "$@"
