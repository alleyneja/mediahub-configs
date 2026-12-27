import importlib.util, io, json, os, subprocess, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path

spec = importlib.util.spec_from_file_location('alt', Path(__file__).parent / 'audio-lang-tag.py')
alt = importlib.util.module_from_spec(spec); spec.loader.exec_module(alt)


def trk(lang='', commentary=False, pos=1):
    return {'index': pos, 'audio_pos': pos, 'codec': 'aac', 'ch': 2, 'lang': lang, 'title': '', 'commentary': commentary}


class Recheck(unittest.TestCase):
    def test_english_majority_is_tagged_even_with_noise_samples(self):
        self.assertEqual(alt.decide_recheck(['en', 'nn', 'en', 'ja', 'en', 'en', 'en'])[0], 'tag')

    def test_a_mostly_foreign_file_stays_held(self):
        self.assertEqual(alt.decide_recheck(['ja', 'ja', 'en', 'ja', 'ja', 'en', 'ja'])[0], 'review')

    def test_borderline_is_held(self):
        self.assertEqual(alt.decide_recheck(['en', 'en', 'en', 'en', 'nn', 'ja', 'es'])[0], 'review')


class Decisions(unittest.TestCase):
    def test_english_original_with_untagged_tracks_is_a_candidate(self):
        self.assertEqual(alt.classify([trk()], 'English', '/x/a.mkv')[0], 'candidate')
        self.assertEqual(alt.classify([trk('und'), trk('', pos=2)], 'English', '/x/a.mkv')[0], 'candidate')

    def test_everything_else_is_left_for_a_human(self):
        c = alt.classify
        self.assertEqual(c([trk()], 'Japanese', '/x/a.mkv')[0], 'review')          # never guess non-English originals
        self.assertEqual(c([trk(), trk('eng', pos=2)], 'English', '/x/a.mkv')[0], 'review')   # mix
        self.assertEqual(c([trk(), trk(pos=2), trk(pos=3)], 'English', '/x/a.mkv')[0], 'review')
        self.assertEqual(c([trk()], 'English', '/x/a.avi')[0], 'review')           # header-only tag impossible
        self.assertEqual(c([], 'English', '/x/a.mkv')[0], 'review')
        self.assertEqual(c([trk('eng')], 'English', '/x/a.mkv')[0], 'stale')

    def test_a_commentary_track_is_ignored(self):
        self.assertEqual(alt.classify([trk(), trk('eng', True, 2)], 'English', '/x/a.mkv')[0], 'candidate')

    def test_tag_only_when_every_sample_is_english(self):
        self.assertEqual(alt.decide(['en', 'en'])[0], 'tag')
        self.assertEqual(alt.decide(['en', 'ja'])[0], 'review')
        self.assertEqual(alt.decide(['nn', 'nn'])[0], 'review')
        self.assertEqual(alt.decide([])[0], 'review')

    def test_mkvpropedit_command_targets_audio_positions(self):
        self.assertEqual(alt.mkvpropedit_args('/f.mkv', [1, 2]),
                         ['mkvpropedit', '/f.mkv', '--edit', 'track:a1', '--set', 'language=eng', '--edit', 'track:a2', '--set', 'language=eng'])


def make_mkv(path, tracks=2):
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black:s=64x64:d=1']
    for _ in range(tracks):
        cmd += ['-f', 'lavfi', '-i', 'sine=d=1']
    cmd += ['-map', '0:v'] + sum((['-map', f'{i + 1}:a'] for i in range(tracks)), []) + ['-c:v', 'libx264', '-c:a', 'aac', path]
    subprocess.run(cmd, check=True)


class RealFiles(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.f = f'{self.d}/a.mkv'
        make_mkv(self.f)
        alt.LOG = f'{self.d}/log.jsonl'
        st = os.stat(self.f)
        self.rec = {'path': self.f, 'title': 't', 'heard': ['en', 'en'], 'action': 'tag', 'why': '', 'positions': [1, 2],
                    'size': st.st_size, 'mtime': st.st_mtime}
        self.dec = f'{self.d}/dec.jsonl'
        open(self.dec, 'w').write(json.dumps(self.rec) + '\n')

    def langs(self):
        return [t['lang'] for t in alt.probe(self.f)[0]]

    def run_apply(self, **kw):
        with redirect_stdout(io.StringIO()) as out:
            alt.cmd_apply(self.dec, **kw)
        return out.getvalue()

    def test_dry_run_changes_nothing(self):
        before = open(self.f, 'rb').read()
        self.assertIn('WOULD', self.run_apply())
        self.assertEqual(open(self.f, 'rb').read(), before)

    def test_write_tags_every_untagged_track_and_undo_restores_them(self):
        self.assertEqual(self.langs(), ['', ''])
        self.run_apply(write=True)
        self.assertEqual(self.langs(), ['eng', 'eng'])
        with redirect_stdout(io.StringIO()):
            alt.cmd_undo(alt.LOG, write=True)
        self.assertTrue(all(l in ('', 'und') for l in self.langs()))   # an empty tag is restored as the equivalent 'und'

    def test_a_file_that_changed_since_it_was_checked_is_skipped(self):
        with open(self.f, 'ab') as fh:
            fh.write(b'\0')
        self.assertIn('SKIP changed', self.run_apply(write=True))
        self.assertEqual(self.langs(), ['', ''])

    def test_review_decisions_are_never_written(self):
        self.rec['action'] = 'review'
        open(self.dec, 'w').write(json.dumps(self.rec) + '\n')
        self.run_apply(write=True)
        self.assertEqual(self.langs(), ['', ''])


if __name__ == '__main__':
    unittest.main()
