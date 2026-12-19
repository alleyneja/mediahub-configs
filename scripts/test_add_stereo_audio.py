import os, subprocess, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))


def run(*cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, check=True, **kw).stdout


def drop_chapter_track(path):
    """Blank the chapter text track, leaving only the chapter list: how the films that failed on 2026-12-18 are laid out."""
    with open(path, "rb") as fh:
        b = bytearray(fh.read())
    at = b.find(b"moov") + 4
    while (at := b.find(b"trak", at)) != -1:
        size = int.from_bytes(b[at - 4:at], "big")
        if b"text" in b[at:at - 4 + size]:
            b[at:at + 4] = b"free"
        at += 4
    with open(path, "wb") as fh:
        fh.write(b)


class AddStereo(unittest.TestCase):
    def read(self, path):
        with open(path) as fh:
            return fh.read()

    def test_mp4_with_chapters_is_converted(self):
        with tempfile.TemporaryDirectory() as d:
            meta, f, log = f"{d}/meta.txt", f"{d}/film.mp4", f"{d}/log"
            with open(meta, "w") as fh:
                fh.write(";FFMETADATA1\n")
                for start, end, name in ((0, 1500, "one"), (1500, 3000, "two")):
                    fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={start}\nEND={end}\ntitle={name}\n")
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
                "-i", meta, "-map", "0:v", "-map", "1:a", "-map_chapters", "2", "-c:v", "mpeg4", "-c:a", "ac3", f)
            drop_chapter_track(f)
            types = run("ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1", f).split()
            self.assertEqual(types, ["video", "audio"])
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            audio = run("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name,channels",
                        "-of", "csv=p=0", f).split()
            self.assertEqual((audio[0], len(audio)), ("aac,2", 2), self.read(log))
            self.assertEqual(len(run("ffprobe", "-v", "error", "-show_chapters", "-of", "csv", f).splitlines()), 2)

    def test_surround_mp4_gets_the_centre_boosted_downmix(self):
        # ffprobe prints "ac3,6," (trailing comma) for these, which must still count as 6 channels
        with tempfile.TemporaryDirectory() as d:
            f, log = f"{d}/film.mp4", f"{d}/log"
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10",
                "-f", "lavfi", "-i", "aevalsrc=0|0|0.3*sin(2*PI*440*t)|0|0|0:c=5.1:d=3", "-c:v", "mpeg4", "-c:a", "ac3", f)
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            out = subprocess.run(["ffmpeg", "-nostdin", "-i", f, "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                                 capture_output=True, text=True).stderr
            peak = float(out.split("max_volume: ")[1].split()[0])
            # measured: the script's own mix gives -10.6 dB here, ffmpeg's default downmix -9.2 dB
            self.assertAlmostEqual(peak, -10.6, delta=0.6, msg=self.read(log))

    def test_m4v_is_converted(self):
        with tempfile.TemporaryDirectory() as d:
            f, log = f"{d}/episode.m4v", f"{d}/log"
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
                "-c:v", "mpeg4", "-c:a", "ac3", "-f", "mp4", f)
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            audio = run("ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                        "-of", "default=nw=1:nk=1", f).split()
            self.assertEqual(audio, ["aac"], self.read(log))
            kind = run("ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of", "default=nw=1:nk=1", f)
            self.assertIn("mp4", kind)             # still the container its name says


if __name__ == "__main__":
    unittest.main()
