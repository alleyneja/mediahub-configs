import importlib.util, os, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ab", os.path.join(HERE, "audio-batch.py"))
ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)


def a(codec, ch, lang="eng", default=0):
    return {"codec_name": codec, "channels": ch, "tags": {"language": lang}, "disposition": {"default": default}}


class SkipReason(unittest.TestCase):
    def test_surround_english_is_converted(self):
        self.assertIsNone(ab.skip_reason([a("eac3", 6, default=1)]))
        self.assertIsNone(ab.skip_reason([a("ac3", 6, "und"), a("aac", 2)]))

    def test_already_stereo_aac(self):
        self.assertIn("already", ab.skip_reason([a("aac", 2)]))

    def test_foreign_first_and_non_first_default_are_converted(self):
        # both languages stay and the stereo track is built from the default one, so nothing skips for these reasons now
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "ger", 1), a("eac3", 6, "eng")]))
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "eng"), a("aac", 2, "jpn", 1)]))

    def test_source_track_is_the_default_one(self):
        self.assertEqual(ab.source_track([a("eac3", 6, "eng"), a("aac", 2, "jpn", 1)]), 1)
        self.assertEqual(ab.source_track([a("eac3", 6, "jpn"), a("eac3", 6, "eng")]), 0)
        self.assertEqual(ab.source_track([a("eac3", 6, "jpn", 1), a("eac3", 6, "eng", 1)]), 0)

    def test_foreign_only_is_converted(self):
        self.assertIsNone(ab.skip_reason([a("eac3", 6, "spa", 1)]))

    def test_no_audio(self):
        self.assertIn("no audio", ab.skip_reason([]))


if __name__ == "__main__":
    unittest.main()
