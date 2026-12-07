import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import match_guard as g


def rec(title, *artists):
    return {"title": title, "artists": [{"name": a} for a in artists]}


class Titles(unittest.TestCase):
    def test_same_song_spellings(self):
        self.assertTrue(g.titles_close("Love U 4 Life", "Love You for Life"))
        self.assertTrue(g.titles_close("Foreign", "Foregin"))
        self.assertTrue(g.titles_close("Magic Man", "Magic Man (feat. Common)"))

    def test_different_songs(self):
        self.assertFalse(g.titles_close("27 Summers", "Summers"))
        self.assertFalse(g.titles_close("Chicago", "25 or 6 to 4"))
        self.assertFalse(g.titles_close("Sorry", "I'm Sorry I Made You Cry"))


class Artists(unittest.TestCase):
    def test_match(self):
        self.assertTrue(g.artists_close("Frank Sinatra", "Frank Sinatra, Axel Stordahl"))
        self.assertTrue(g.artists_close("Pali", "Pati"))  # MusicBrainz spelling variant
        self.assertTrue(g.artists_close("Ye, Kanye West & Malik Yusef", "Kanye West, Malik Yusef"))

    def test_no_match(self):
        self.assertFalse(g.artists_close("Ye", "Rayburn Anthony"))
        self.assertFalse(g.artists_close("Lil Wayne", "Lil Baby"))  # generic word only
        self.assertFalse(g.artists_close("Frank Sinatra", "Bing Crosby"))


class CloseRecording(unittest.TestCase):
    def test_wrong_song_with_similar_title_is_rejected(self):
        # Ye "GOOD Morning Luv" came in as Rayburn Anthony at 0.99
        res = [{"score": 0.99, "recordings": [rec("Good Morning Love", "Rayburn Anthony")]}]
        self.assertIsNone(g.close_recording(res, "GOOD Morning Luv", "Ye", 0.85))

    def test_artist_found_beyond_the_best_recording(self):
        res = [{"score": 0.97, "recordings": [rec("High Hopes", "Bing Crosby"),
                                              rec("High Hopes", "Frank Sinatra")]}]
        hit = g.close_recording(res, "High Hopes", "Frank Sinatra", 0.85)
        self.assertEqual(hit[1]["artists"][0]["name"], "Frank Sinatra")

    def test_low_score_result_ignored(self):
        res = [{"score": 0.6, "recordings": [rec("High Hopes", "Frank Sinatra")]}]
        self.assertIsNone(g.close_recording(res, "High Hopes", "Frank Sinatra", 0.85))


class UploadTitle(unittest.TestCase):
    def test_names_track(self):
        ok = [
            ("Martians vs. Goblins", "Game ft. Lil Wayne & Tyler The Creator - Martians vs. Goblins", ["The Game"]),
            ("Look At Me Now", "Lil Boosie ft. Big Head - Look at me now", ["Boosie Badazz"]),
            ("Mi Burrito Sabanero - Tuki Tuki Tuki Tuki", "Mi Burrito Sabanero (Tuki Tuki Tuki Tuki)", ["Los Villancicos"]),
            ("CAP.III CELOS: Pienso en tu mirá", "PIENSO EN TU MIRÁ (Cap.3: Celos)", ["ROSALÍA"]),
            ("Paddington Freestyle", "RUSS - PADDINGTON ( FREESTYLE ) LYRICS", ["Russ"]),
            ("Play Lofi Music Sir", "Play Lofi Music Sir", ["Chillhop Music"]),
            ("Da Slumz", "Da Slumz", ["Ye"]),
        ]
        for track, upload, artists in ok:
            self.assertTrue(g.upload_names_track(track, upload, artists), (track, upload))

    def test_does_not_name_track(self):
        bad = [
            ("YUGO", "Yugo Se Shapit Manav", ["Ye"]),
            ("Sorry", "Frank Sinatra   Sorry Seems To Be The Hardest Word   With Lyrics", ["Frank Sinatra"]),
            ("You and Your Beautiful Eyes (from At War With the Army)",
             "The Navy Gets The Gravy But The Army Gets The Beans", ["Dean Martin"]),
            ("Bay", "PHÚC NELLY ON DECK Set nhạc Phiêu như bay – Cháy như lửa", ["Nelly"]),
            ("Track 1", "Flower boy zm-GOLIDE-[Track 1] Official Audio", ["Snoh Aalegra"]),
        ]
        for track, upload, artists in bad:
            self.assertFalse(g.upload_names_track(track, upload, artists), (track, upload))


class VersionTags(unittest.TestCase):
    """#95: a version-tagged track must not accept the plain version, or the reverse."""
    def test_tagged_want_rejects_plain_recording(self):
        for want in ["Always Be My Baby (Def Classic radio version)", "Forever (live at Tokyo Dome)",
                     "Underneath the Stars (Drifting re\u2010mix)", "I Am Free (writing session rough demo)",
                     "One Sweet Day (Chucky\u2019s remix)"]:
            plain = want.split(" (")[0]
            self.assertFalse(g.titles_close(want, plain), want)

    def test_plain_want_rejects_tagged_recording(self):
        self.assertFalse(g.titles_close("Forever", "Forever (live at Tokyo Dome)"))
        self.assertFalse(g.titles_close("Housequake", "Housequake (7Minutes MoQuake) - remix"))

    def test_same_tags_still_match(self):
        self.assertTrue(g.titles_close("Fantasy (Def club mix)", "Fantasy (Def Club Mix)"))
        self.assertTrue(g.titles_close("Underneath the Stars (Drifting re\u2010mix)", "Underneath the Stars (Drifting Remix)"))
        self.assertTrue(g.titles_close("Forever (live at Tokyo Dome)", "Forever (Live at Tokyo Dome)"))

    def test_non_version_brackets_still_ignored(self):
        self.assertTrue(g.titles_close("Magic Man", "Magic Man (feat. Common)"))
        self.assertTrue(g.titles_close("Fantasy", "Fantasy (2015 Remastered)"))
        self.assertTrue(g.titles_close("Fantasy", "Fantasy (Album Version)"))

    def test_song_names_containing_a_tag_word(self):
        self.assertTrue(g.titles_close("Live Forever", "Live Forever"))
        self.assertTrue(g.upload_names_track("Live Forever", "Oasis - Live Forever (Official Audio)", ["Oasis"]))
        self.assertTrue(g.upload_names_track("Mix Up", "Artist - Mix Up", ["Artist"]))

    def test_upload_version_mismatch(self):
        no = [
            ("Forever", "Prince - Forever In My Life - Audio only (live)", ["Prince"]),
            ("Forever in My Life", "Prince - Forever In My Life - Audio only (live)", ["Prince"]),
            ("Starfish and Coffee", "Prince - Starfish and Coffee with the Muppets (live TV)", ["Prince"]),
            ("Always Be My Baby (Def Classic radio version)", "Mariah Carey - Always Be My Baby (Official Audio)", ["Mariah Carey"]),
            ("Underneath the Stars (Drifting re\u2010mix)", "Mariah Carey - Underneath the Stars", ["Mariah Carey"]),
            ("Housequake", "Prince - Housequake (7Minutes MoQuake) remix", ["Prince"]),
        ]
        for track, upload, artists in no:
            self.assertFalse(g.upload_names_track(track, upload, artists), (track, upload))

    def test_upload_matching_version(self):
        yes = [
            ("Forever (live at Tokyo Dome)", "Mariah Carey - Forever (Live at Tokyo Dome)", ["Mariah Carey"]),
            ("Fantasy (Def club mix)", "Mariah Carey - Fantasy - Def Club Mix", ["Mariah Carey"]),
            ("Housequake", "Prince - Housequake (Official Audio)", ["Prince"]),
        ]
        for track, upload, artists in yes:
            self.assertTrue(g.upload_names_track(track, upload, artists), (track, upload))

    def test_artist_name_with_tag_word_is_ignored(self):
        self.assertTrue(g.upload_names_track("Sorry", "Live - Sorry (Official Video)", ["Live"]))


class TooLong(unittest.TestCase):
    """#95: right song with a video intro. Real cases from #94."""
    def test_intro_cases_flagged(self):
        for real, want in [(216.0, 199.0), (190.0, 178.0), (232.0, 204.0)]:  # +17 +12 +28 s
            self.assertTrue(g.too_long(real, want, 10, "How Am I Doin'"), (real, want))

    def test_normal_rounding_passes(self):
        self.assertEqual(g.too_long(246.8, 240.7, 10, "Forever"), "")
        self.assertEqual(g.too_long(205.0, 199.0, 10, "Song"), "")

    def test_unknown_lengths_never_block(self):
        self.assertEqual(g.too_long(0, 200, 10), "")
        self.assertEqual(g.too_long(300, 0, 10), "")

    def test_version_tagged_gets_extra_room(self):
        self.assertEqual(g.too_long(250.0, 230.0, 10, "Forever (live at Tokyo Dome)"), "")
        self.assertTrue(g.too_long(250.0, 230.0, 10, "Forever"))


if __name__ == "__main__":
    unittest.main()
