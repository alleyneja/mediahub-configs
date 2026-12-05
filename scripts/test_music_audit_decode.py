"""Decode-health classification for music-fingerprint-audit.py (mediahub-issues #94)."""
import importlib.util
import os
import unittest

_spec = importlib.util.spec_from_file_location(
    "audit", os.path.join(os.path.dirname(os.path.abspath(__file__)), "music-fingerprint-audit.py"))
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


class ParseDecodeLog(unittest.TestCase):
    def test_timestamp_warnings_are_not_damage(self):
        log = ("[aist#0:0/mp3 @ 0x1] Application provided invalid, non monotonically increasing dts to muxer\n"
               "size=N/A time=00:03:25.10 bitrate=N/A speed= 300x\r")
        self.assertEqual(audit.parse_decode_log(log), (0, 205.1))

    def test_cover_art_noise_is_not_damage(self):
        log = ("[mjpeg @ 0x2] unable to decode APP fields: Invalid data found when processing input\n"
               "size=N/A time=00:01:05.00 bitrate=N/A\r")
        self.assertEqual(audit.parse_decode_log(log)[0], 0)

    def test_real_errors_counted_without_follow_up_lines(self):
        log = ("[mp3float @ 0x3] Header missing\n"
               "[aist#0:0/mp3 @ 0x4] Error submitting packet to decoder: Invalid data found when processing input\n"
               "[flac @ 0x5] invalid sync code\n"
               "size=N/A time=00:01:45.00 bitrate=N/A\r")
        self.assertEqual(audit.parse_decode_log(log), (2, 105.0))

    def test_no_progress_line_means_nothing_decoded(self):
        self.assertEqual(audit.parse_decode_log("[flac @ 0x6] invalid sync code\n")[1], 0.0)


class DecodeClass(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(audit.decode_class(0, 212.0, 212.3), "clean")

    def test_few_errors_full_length_is_a_glitch(self):
        self.assertEqual(audit.decode_class(3, 211.0, 212.0), "glitch")

    def test_many_errors_is_damaged(self):
        self.assertEqual(audit.decode_class(9, 166.0, 166.0), "damaged")

    def test_truncated_is_damaged_even_without_errors(self):
        self.assertEqual(audit.decode_class(1, 105.0, 258.0), "damaged")

    def test_unknown_expected_length_only_uses_errors(self):
        self.assertEqual(audit.decode_class(0, 10.0, 0.0), "clean")


if __name__ == "__main__":
    unittest.main()
