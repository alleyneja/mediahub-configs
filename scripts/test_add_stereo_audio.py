import json, os, subprocess, tempfile, unittest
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

    def convert(self, d, backups):
        f = f"{d}/film.mkv"
        run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
            "-c:v", "mpeg4", "-c:a", "ac3", f)
        with open(f, "rb") as fh:
            before, inode = fh.read(), os.stat(f).st_ino
        run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": backups, "LOG": f"{d}/log"})
        kept = os.path.normpath(backups + "/" + f)      # the script keeps the path under BACKUPS
        self.assertNotEqual(os.stat(f).st_ino, inode, self.read(f"{d}/log"))
        with open(kept, "rb") as fh:
            self.assertEqual(fh.read(), before)
        return os.stat(kept).st_ino, inode

    def test_the_original_is_kept_without_copying_it(self):
        with tempfile.TemporaryDirectory() as d:
            kept, original = self.convert(d, f"{d}/backups")
            self.assertEqual(kept, original)                # a second name for the same data

    def test_copies_the_original_when_it_cannot_be_linked(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory(dir="/dev/shm") as other:
            self.assertNotEqual(os.stat(d).st_dev, os.stat(other).st_dev)
            self.convert(d, other)

    def test_unreadable_cover_art_is_kept_and_does_not_fail_the_file(self):
        # the two Twilight films: poster attachments ffmpeg cannot parse, which it reads as 0x0 video
        with tempfile.TemporaryDirectory() as d:
            f, log, art = f"{d}/film.mkv", f"{d}/log", f"{d}/poster.jpg"
            with open(art, "wb") as fh:
                fh.write(b"\xff\xd8 not really a picture " * 20)
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
                "-attach", art, "-metadata:s:t", "mimetype=image/jpeg", "-c:v", "mpeg4", "-c:a", "ac3", f)
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            audio = run("ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name",
                        "-of", "default=nw=1:nk=1", f).split()
            self.assertEqual(audio, ["aac", "ac3"], self.read(log))
            os.mkdir(f"{d}/out")
            subprocess.run(["ffmpeg", "-v", "quiet", "-y", "-i", f, "-map", "0:v:1", "-c", "copy", "-frames:v", "1",
                            "-update", "1", "-f", "image2", f"{d}/out/kept.jpg"], check=True)
            with open(art, "rb") as a, open(f"{d}/out/kept.jpg", "rb") as b:
                self.assertEqual(a.read(), b.read())          # byte for byte

    def test_a_half_written_backup_is_not_trusted(self):
        # what a kill during the backup copy leaves behind
        with tempfile.TemporaryDirectory() as d:
            f, log = f"{d}/film.mkv", f"{d}/log"
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
                "-c:v", "mpeg4", "-c:a", "ac3", f)
            with open(f, "rb") as fh:
                original = fh.read()
            bk = f"{d}/backups/" + f                    # f is outside /mnt/media, so the whole path is mirrored
            os.makedirs(os.path.dirname(bk))
            with open(bk, "wb") as fh:
                fh.write(original[:1000])
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            with open(bk, "rb") as fh:
                self.assertEqual(fh.read(), original)

    def test_mkv_cover_art_and_fonts_stay_attachments(self):
        with tempfile.TemporaryDirectory() as d:
            f, log, art, font = f"{d}/film.mkv", f"{d}/log", f"{d}/cover.jpg", f"{d}/sub.ttf"
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64", "-frames:v", "1", "-update", "1", art)
            with open(font, "wb") as fh:
                fh.write(b"not really a font " * 50)
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=3:s=128x72:r=10", "-f", "lavfi", "-i", "sine=d=3",
                "-attach", art, "-metadata:s:t:0", "mimetype=image/jpeg", "-attach", font, "-metadata:s:t:1", "mimetype=font/ttf",
                "-c:v", "mpeg4", "-c:a", "ac3", f)

            def layout():
                j = json.loads(run("mkvmerge", "-J", f))
                return ([t["type"] for t in j["tracks"]], [(a["file_name"], a["content_type"], a["size"]) for a in j["attachments"]])
            before = layout()
            self.assertEqual(before[0], ["video", "audio"])
            run(os.path.join(HERE, "add-stereo-audio.sh"), f, env={**os.environ, "BACKUPS": f"{d}/backups", "LOG": log})
            self.assertEqual(layout(), (["video", "audio", "audio"], before[1]), self.read(log))


if __name__ == "__main__":
    unittest.main()
