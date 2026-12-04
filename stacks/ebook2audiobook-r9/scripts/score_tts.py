#!/usr/bin/env python3
"""Score a TTS audiobook by Whisper round-trip: WER of a Whisper transcript (SRT from
SubGen's /asr) against the source text, plus every mismatched span for eyeballing.

    score_tts.py <reference.txt> <transcript.srt> [<transcript2.srt> ...]

Reuses wer_cer.py from stacks/subgen-r9/scripts. Before that tool's own normalization
(which deletes punctuation), dashes and slashes become spaces and "%" becomes "percent";
otherwise "activity—it's" scores as one word against Whisper's "activity, it's".

Absolute WER includes Whisper's own mistakes. Compare engines on the SAME reference:
errors common to every engine are transcription/reference noise, the differences are
the TTS. Stdlib only.
"""
import difflib
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'subgen-r9', 'scripts'))
from wer_cer import _normalize, word_error_rate  # noqa: E402
from extract_srt_text import extract_text  # noqa: E402


def prenorm(s):
    s = re.sub(r'[\-‐-―/•]', ' ', s)
    s = s.replace('%', ' percent').replace('&', ' and ')
    return s


def main():
    ref = prenorm(open(sys.argv[1], encoding='utf-8').read())
    for path in sys.argv[2:]:
        hyp = prenorm(extract_text(path))
        r = word_error_rate(ref, hyp)
        print(f'== {path}\nWER {r["wer"]:.1%}  (sub {r["substitutions"]}, del {r["deletions"]}, '
              f'ins {r["insertions"]}, ref words {r["ref_word_count"]})')
        a, b = _normalize(ref).split(), _normalize(hyp).split()
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op != 'equal':
                print(f'  {op:7} ref: {" ".join(a[i1:i2])[:70]!r:72} heard: {" ".join(b[j1:j2])[:70]!r}')


if __name__ == '__main__':
    main()
