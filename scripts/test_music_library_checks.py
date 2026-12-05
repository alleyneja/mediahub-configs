import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import music_library_checks as c

R = "/data/media/music"


def trk(rk, artist, album, path, title, disc=1):
    return {"parentRatingKey": rk, "grandparentTitle": artist, "parentTitle": album, "parentIndex": disc,
            "title": title, "Media": [{"Part": [{"file": f"{R}/{path}"}]}]}


class Plex(unittest.TestCase):
    def test_split_folder(self):
        t = [trk("2", "DRAM", "Big Baby D.R.A.M.", f"DRAM/Big Baby (2016)/{i}.flac", f"s{i}") for i in range(7)]
        t += [trk("1", "DRAM", "Big Baby D.R.A.M.", f"DRAM/Big Baby (2016)/{i}.flac", f"s{i}") for i in range(7, 22)]
        out = c.plex_findings(t)
        self.assertEqual([o[0] for o in out], ["plex:split"])
        self.assertIn("merge?ids=2", out[0][3])

    def test_disc_subfolders_are_one_album(self):
        t = [trk("1", "Green Day", "American Idiot", f"Green Day/American Idiot (2004)/Digital Media 0{d}/{i}.flac",
                 f"d{d}s{i}", d) for d in (1, 2) for i in range(5)]
        self.assertEqual(c.plex_findings(t), [])

    def test_mixed_albums(self):
        t = [trk("1", "Collective Soul", "Collective Soul", "Collective Soul/Collective Soul (1995)/a.flac", "Gel"),
             trk("1", "Collective Soul", "Collective Soul", "Collective Soul/Collective Soul (2009)/b.flac", "Fuzzy")]
        self.assertEqual([o[0] for o in c.plex_findings(t)], ["plex:mixed"])

    def test_repeated_disc(self):
        songs = ["Silent Night", "Deck the Halls", "O Holy Night", "Joy to the World"]
        t = [trk("1", "Nat King Cole", "The Christmas Song", f"Nat King Cole/TCS (1960)/L{d} 0{d}/{s}.mp3", s, d)
             for d in (1, 2) for s in songs]
        self.assertEqual([o[0] for o in c.plex_findings(t)], ["plex:repeat"])

    def test_duplicate_editions_and_known_list(self):
        t = [trk("1", "Fleetwood Mac", "Greatest Hits", "Fleetwood Mac/Greatest Hits (1971)/a.flac", "a"),
             trk("2", "Fleetwood Mac", "Greatest Hits", "Fleetwood Mac/Greatest Hits (1988)/b.flac", "b")]
        self.assertEqual([o[0] for o in c.plex_findings(t)], ["plex:duplicate"])
        self.assertEqual(c.plex_findings(t, frozenset({"fleetwood mac | greatest hits"})), [])


class Lidarr(unittest.TestCase):
    def alb(self, i, title, typ="Album", sec=(), have=8, total=12, releases=()):
        return {"id": i, "title": title, "albumType": typ, "secondaryTypes": list(sec),
                "statistics": {"trackFileCount": have, "trackCount": total}, "releases": list(releases)}

    def test_reasons(self):
        studio = self.alb(1, "Life for Rent")
        hits = self.alb(2, "Greatest Hits", sec=["Compilation"], have=31, total=31)
        miss = [{"title": "White Flag", "mediumNumber": 1, "absoluteTrackNumber": 1},
                {"title": "Feel", "mediumNumber": 1, "absoluteTrackNumber": 12},
                {"title": "Closer", "mediumNumber": 1, "absoluteTrackNumber": 11}]
        owned = {"white flag": "Greatest Hits"}
        r = c.missing_reasons(studio, [studio, hits], miss, owned, {"feel": (3, 0, "no match")}, False)
        self.assertEqual(r[0][3], "never tried by lidarr-downloader")  # studio album: no owned skip
        self.assertTrue(r[1][3].startswith("downloader failed 3x"))
        r = c.missing_reasons(hits, [studio, hits], miss[:1], {"white flag": "Life for Rent"}, {}, False)
        self.assertTrue(r[0][3].startswith("skipped on purpose"))

    def test_edition_hint(self):
        a = self.alb(1, "Life for Rent", have=12, total=19, releases=[
            {"id": 68544, "monitored": True, "trackCount": 19, "title": "Life for Rent", "format": "CD", "country": ["Russia"]},
            {"id": 68557, "monitored": False, "trackCount": 12, "format": "Digital Media", "country": []}])
        self.assertIn("release 68557", c.edition_hint(a))
        a["statistics"]["trackFileCount"] = 8
        self.assertEqual(c.edition_hint(a), "")


if __name__ == "__main__":
    unittest.main()
