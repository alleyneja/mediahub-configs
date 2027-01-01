"""Matching and linking rules of disk_guard.py. Run: python3 -m unittest test_disk_guard"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import disk_guard as dg

HOMECOMING = "HOMECOMING: THE LIVE ALBUM"


def T(id, title, sec, num=None, disc=1, has=False):
    return {"id": id, "title": title, "duration": int(sec * 1000), "hasFile": has,
            "trackNumber": str(num or id), "mediumNumber": disc}


def F(rel, sec, title="", album="", num=0, disc=0, lossless=False, bitrate=320, free=True):
    return {"rel": rel, "length": sec, "title": title, "album": album, "track": num,
            "disc": disc, "lossless": lossless, "bitrate": bitrate, "free": free}


def plan(tracks, files, album="Album", wanted=None, **kw):
    wanted = [t for t in tracks if not t["hasFile"]] if wanted is None else wanted
    return dg.match(wanted, tracks, files, album, kw.pop("artist", "Artist"), **kw)


def links(p):
    return {t["id"]: f["rel"] for t, f in p.links}


def unsure(p):
    return {t["id"] for t, _, _ in p.unsure}


class TitleTest(unittest.TestCase):
    def test_clear_when_only_spelling_or_credits_differ(self):
        for want, got in [
            ("Don’t Hurt Yourself", "Don't Hurt Yourself"), ("Deja vu", "Déjà Vu (feat. Jay-Z)"),
            ("Flawless / Feeling Myself", "Flawless + Feeling Myself"),
            ("$100,000,000", "$100, 000,000"), ("Bug a Boo (interlude)", "Bug A Boo - Interlude"),
            ("Song", "Song (Remastered 2011)"), ("Song", "Song - 2009 Remaster"),
            ("Song", "Song [Explicit]"), ("Song (Part 2)", "Song, Pt. 2"), ("夜に駆ける", "夜に駆ける"),
            ("Song", "Song ft. Somebody"), ("Hello", "Artist - Hello"),
        ]:
            self.assertEqual(dg.compare_titles(want, got, "Album", "Artist")[0], "clear", (want, got))

    def test_version_difference_is_unsure_both_ways(self):
        for tag in ("live", "remix", "acoustic", "instrumental", "demo", "clean", "sped up", "slowed",
                    "Taylor’s Version", "radio edit", "DJ X Remix", "Live at Wembley", "a cappella"):
            for pair in (("Song", f"Song ({tag})"), (f"Song ({tag})", "Song"), ("Song", f"Song - {tag}")):
                self.assertEqual(dg.compare_titles(*pair, "Album", "Artist")[0], "unsure", pair)

    def test_different_songs(self):
        for want, got in [("Song", "Other"), ("Song (Part 1)", "Song (Part 2)"), ("が", "か"),
                          ("Symphony No. 5 - Allegro", "Symphony No. 5 - Andante"), ("", ""),
                          ("Company Pt. 4", "Company Pt. 3"), ("Live Forever", "Forever")]:
            self.assertEqual(dg.compare_titles(want, got, "Album", "Artist")[0], "none", (want, got))

    def test_qualifier_naming_the_album_is_not_a_version(self):
        for got in ("Welcome - Homecoming Live", "Welcome - Homecoming Live Bonus Track"):
            self.assertEqual(dg.compare_titles("Welcome", got, HOMECOMING, "Beyoncé")[0], "clear")
            self.assertEqual(dg.compare_titles("Welcome", got, "Lemonade", "Beyoncé")[0], "unsure")
        # a bare marker does not name the album, nor does a marker the album title lacks
        self.assertEqual(dg.compare_titles("Welcome", "Welcome (Live)", HOMECOMING, "x")[0], "unsure")
        self.assertEqual(dg.compare_titles("Cry", "Cry (Justified Remix)", "Justified", "x")[0], "unsure")

    def test_file_name_title(self):
        for name, want in [("01 - Welcome.mp3", "Welcome"), ("Adele - 25 - 03 - Hello.flac", "Hello"),
                           ("A - B - THE ALBUM - 28 - Deja Vu (feat. X) - Live.flac", "Deja Vu (feat. X) - Live"),
                           ("07. Foo.mp3", "Foo")]:
            self.assertEqual(dg.name_title("x/" + name), (want, True))
        self.assertEqual(dg.name_title("x/Foo.mp3"), ("Foo", False))


class MatchTest(unittest.TestCase):
    def test_links_within_three_seconds_only(self):
        p = plan([T(1, "Song", 200), T(2, "Tune", 200)],
                 [F("Album/01 - Song.mp3", 203), F("Album/02 - Tune.mp3", 203.5)])
        self.assertEqual((set(links(p)), unsure(p)), ({1}, {2}))

    def test_no_match_downloads(self):
        p = plan([T(1, "Song", 200)], [F("Album/01 - Other.mp3", 200)])
        self.assertEqual((links(p), unsure(p)), ({}, set()))

    def test_unknown_length_is_unsure(self):
        self.assertEqual(unsure(plan([T(1, "Song", 0)], [F("Album/01 - Song.mp3", 200)])), {1})
        self.assertEqual(unsure(plan([T(1, "Song", 200)], [F("Album/01 - Song.mp3", 0)])), {1})

    def test_prefers_lossless_then_bitrate(self):
        files = [F("Album/01 - Song.mp3", 200, bitrate=320), F("Album/Song.flac", 201, lossless=True, bitrate=900),
                 F("Album/Song.mp3", 200, bitrate=128)]
        self.assertEqual(links(plan([T(1, "Song", 200)], files))[1], "Album/Song.flac")
        self.assertEqual(links(plan([T(1, "Song", 200)], files[::2]))[1], "Album/01 - Song.mp3")

    def test_tie_is_unsure(self):
        p = plan([T(1, "Song", 200)], [F("Album/01 - Song.mp3", 200), F("Album/Song.mp3", 200)])
        self.assertEqual((links(p), unsure(p)), ({}, {1}))

    def test_clear_copies_far_apart_are_not_the_same_recording(self):
        p = plan([T(1, "Song", 200)], [F("Album/a/01 - Song.flac", 197.5, lossless=True), F("Album/01 - Song.mp3", 202.5)])
        self.assertEqual((links(p), unsure(p)), ({}, {1}))

    def test_repeated_title_told_apart_by_length(self):
        tracks = [T(10, "I Been On", 160), T(40, "I Been On", 145)]
        p = plan(tracks, [F("Album/10 - I Been On.flac", 160.2), F("Album/40 - I Been On.flac", 144.7)])
        self.assertEqual(links(p), {10: "Album/10 - I Been On.flac", 40: "Album/40 - I Been On.flac"})
        # one file only: it is the other track's, so it must not hold this one back
        p = plan(tracks, [F("Album/40 - I Been On.flac", 144.7)])
        self.assertEqual((set(links(p)), unsure(p)), ({40}, set()))

    def test_spare_copy_of_an_owned_track_does_not_hold_its_namesake(self):
        p = plan([T(10, "I Been On", 160), T(40, "I Been On", 145, has=True)], [F("Album/40 - I Been On.flac", 144.7)])
        self.assertEqual((links(p), unsure(p)), ({}, set()))

    def test_same_title_and_length_needs_the_track_number(self):
        tracks = [T(1, "Skit", 30), T(2, "Skit", 31)]
        p = plan(tracks, [F("Album/a.mp3", 30, "Skit", "Album", 1), F("Album/b.mp3", 31, "Skit", "Album", 2)])
        self.assertEqual(links(p), {1: "Album/a.mp3", 2: "Album/b.mp3"})
        p = plan(tracks, [F("Album/a.mp3", 30, "Skit", "Album")])
        self.assertEqual((links(p), unsure(p)), ({}, {1, 2}))

    def test_studio_file_wins_over_untracked_live_one(self):
        p = plan([T(1, "Song", 200)], [F("Album/03 - Song (live).flac", 200, lossless=True), F("Album/01 - Song.mp3", 200)])
        self.assertEqual(links(p), {1: "Album/01 - Song.mp3"})

    def test_clean_tag_cannot_hide_a_live_file_name_or_album(self):
        p = plan([T(1, "Song", 200)], [F("Album/01 - Song (live).mp3", 200, "Song")])
        self.assertEqual(unsure(p), {1})
        p = plan([T(1, "Song", 200)], [F("Live in Paris (2001)/01 - Song.mp3", 200, "Song", "Live in Paris")])
        self.assertEqual((links(p), unsure(p)), ({}, {1}))

    def test_live_album_does_not_take_a_studio_or_other_live_file(self):
        for other in ("Studio", "Live in Rome"):
            p = plan([T(1, "Song", 200)], [F(f"{other}/01 - Song.mp3", 200, "Song", other)], album="Live in Paris")
            self.assertEqual((links(p), unsure(p)), ({}, {1}))

    def test_another_albums_file_is_held_never_linked(self):
        for f in (F("Hits (2001)/01 - Song.mp3", 200, "Song", "Hits"),   # both say Hits
                  F("Hits (2001)/01 - Song.mp3", 200, "Song", "Album"),  # sits with Hits' files
                  F("Album (2001)/01 - Song.mp3", 200, "Song", "Hits"),
                  F("01 - Song.mp3", 200, "Song")):                      # says nothing
            p = plan([T(1, "Song", 200)], [f])
            self.assertEqual((links(p), unsure(p)), ({}, {1}), f)
        self.assertEqual(set(links(plan([T(1, "Song", 200)], [F("01 - Song.mp3", 200, "Song", "Album")]))), {1})

    def test_file_not_known_to_be_free_is_held(self):
        p = plan([T(1, "Song", 200)], [F("Album/01 - Song.mp3", 200, free=False)])
        self.assertEqual((links(p), unsure(p)), ({}, {1}))
        # ... and does not outrank a free copy
        p = plan([T(1, "Song", 200)], [F("Album/Song.flac", 200, lossless=True, free=False),
                                       F("Album/01 - Song.mp3", 200)])
        self.assertEqual(links(p), {1: "Album/01 - Song.mp3"})

    def test_tag_and_name_disagree(self):
        p = plan([T(1, "Song", 200)], [F("Album/01 - Other.mp3", 200, "Song")])
        self.assertEqual(unsure(p), {1})

    def test_various_artists_only_from_the_same_album(self):
        p = plan([T(1, "Hello", 200)], [F("Hits 2/01 - Hello.mp3", 200, "Hello", "Hits 2")], album="Hits 1",
                 various=True)
        self.assertEqual((links(p), unsure(p)), ({}, set()))
        p = plan([T(1, "Hello", 200)], [F("Hits 1 (1999)/01 - Hello.mp3", 200)], album="Hits 1", various=True)
        self.assertEqual(set(links(p)), {1})

    def test_intro_of_another_album_is_another_track(self):
        # J. Cole "Intro (The Warm Up)" and KOD's "Intro" are both 107 s
        for want, got in (("Intro (The Warm Up)", "Intro"), ("Intro", "Intro"), ("Interlude", "Interlude")):
            p = plan([T(1, want, 107)], [F(f"KOD (2018)/01 - {got}.flac", 107, got, "KOD")], album="The Warm Up")
            self.assertEqual((links(p), unsure(p)), ({}, set()), want)
        p = plan([T(1, "Intro", 107)], [F("KOD (2018)/01 - Intro.flac", 107, "Intro", "KOD")], album="KOD")
        self.assertEqual(set(links(p)), {1})

    def test_track_without_lidarr_id_is_never_linked(self):
        t = T(1, "Song", 200)
        del t["id"]
        p = plan([t], [F("Album/01 - Song.mp3", 200)])
        self.assertEqual((p.links, len(p.unsure)), ([], 1))


class QualityTest(unittest.TestCase):
    def test_names(self):
        for args, want in [(("flac", 900, 16), 6), (("flac", 1800, 24), 21), (("mp3", 320, 0), 4),
                           (("mp3", 245, 0), 34), (("mp3", 256, 0), 3), (("mp3", 20, 0), 0),
                           (("mp3", 245, 0, True), 2), (("mp3", 190, 0, True), 8),
                           (("m4a", 256, 16), 10), (("alac", 900, 16), 7), (("opus", 128, 0), 0)]:
            self.assertEqual(dg.quality(*args)["quality"]["id"], want, args)


class Lidarr:
    """Enough of the API: one artist folder, one album."""

    def __init__(self, tracks, tracked=(), fail=None, import_works=True, unmapped=(), others=None):
        self.tracks, self.tracked, self.fail, self.works = tracks, tracked, fail, import_works
        self.unmapped, self.asked = unmapped, []
        self.files = {3: tracked, **({4: ()} if others is None else others)}  # artist id -> paths
        self.posts = []

    def __call__(self, endpoint, method="GET", data=None, params=None):
        if self.fail and endpoint.startswith(self.fail):
            return {"error": "boom"}
        self.asked.append(endpoint)
        if method == "POST":
            self.posts.append(data)
            if self.works:
                ids = {i for f in data["files"] for i in f["trackIds"]}
                self.tracks = [{**t, "hasFile": t["hasFile"] or t["id"] in ids} for t in self.tracks]
            return {"id": 5}
        if endpoint == "command/5":
            return {"status": "completed"}
        if endpoint == "trackfile?unmapped=true":
            return [{"path": p} for p in self.unmapped]
        if endpoint.startswith("trackfile"):
            return [{"path": p} for p in self.files[int(endpoint.split("=")[1])]]
        if endpoint == "artist":
            return [{"id": i} for i in self.files]
        if endpoint.startswith("track?"):
            return self.tracks
        raise AssertionError(endpoint)


ALBUM = {"id": 9, "title": "Album", "artist": {"id": 3, "artistName": "Artist", "path": "/data/music/Artist"},
         "releases": [{"id": 70, "monitored": False}, {"id": 71, "monitored": True}]}


SONG = "/data/music/Artist/Album (2001)/01 - Song.mp3"


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "Artist", "Album (2001)", "CD 01"))
        self.read = lambda path: F("", 200, codec_title(path))

    def put(self, rel):
        open(os.path.join(self.root, "Artist", rel), "w").close()

    def run_guard(self, api, tracks):
        return dg.find(ALBUM, tracks, tracks, api, self.root, read=self.read)

    def test_finds_untracked_in_subfolders_and_links_with_lidarr_paths(self):
        self.put("Album (2001)/CD 01/01 - Song.mp3")
        self.put("Album (2001)/02 - Tune.mp3")
        self.put("Album (2001)/cover.jpg")
        tracks = [T(1, "Song", 200), T(2, "Tune", 200)]
        api = Lidarr(tracks, ["/data/music/Artist/Album (2001)/02 - Tune.mp3"],
                     unmapped=["/data/music/Artist/Album (2001)/CD 01/01 - Song.mp3"])
        p = self.run_guard(api, tracks)
        self.assertEqual((set(links(p)), unsure(p)), ({1}, set()))
        self.assertEqual(dg.link(ALBUM, p, api, sleep=lambda s: None), {1})
        body = api.posts[0]
        self.assertEqual((body["name"], body["importMode"]), ("ManualImport", "move"))
        f = body["files"][0]
        self.assertEqual(f["path"], "/data/music/Artist/Album (2001)/CD 01/01 - Song.mp3")
        self.assertEqual((f["trackIds"], f["albumReleaseId"], f["albumId"], f["artistId"],
                          f["disableReleaseSwitching"]), ([1], 71, 9, 3, True))

    def test_import_that_did_not_take_is_not_reported_as_linked(self):
        self.put("Album (2001)/01 - Song.mp3")
        tracks = [T(1, "Song", 200)]
        api = Lidarr(tracks, import_works=False, unmapped=[SONG])
        self.assertEqual(dg.link(ALBUM, self.run_guard(api, tracks), api, sleep=lambda s: None), set())

    def test_file_linked_to_another_artist_is_held(self):
        # Lidarr lists it under that artist only: Big Sean's "Mercy" sits in Ye's folder
        self.put("Album (2001)/01 - Song.mp3")
        tracks = [T(1, "Song", 200)]
        p = self.run_guard(Lidarr(tracks, others={4: [SONG]}), tracks)
        self.assertEqual((p.links, unsure(p)), ([], {1}))
        self.assertIn("another artist", p.unsure[0][2])

    def test_file_in_no_list_at_all_is_linked(self):
        # HOMECOMING and NITROUS: neither tracked nor in Lidarr's unmapped list
        self.put("Album (2001)/01 - Song.mp3")
        tracks = [T(1, "Song", 200)]
        p = self.run_guard(Lidarr(tracks, others={4: ["/data/music/Else/a.mp3"]}), tracks)
        self.assertEqual((set(links(p)), unsure(p)), ({1}, set()))

    def test_failed_ownership_request_holds(self):
        self.put("Album (2001)/01 - Song.mp3")
        tracks = [T(1, "Song", 200)]
        for fail in ("artist", "trackfile?artistId=5"):
            p = self.run_guard(Lidarr(tracks, fail=fail, others={4: (), 5: ()}), tracks)
            self.assertEqual((p.links, unsure(p)), ([], {1}), fail)
            self.assertIn("could not check", p.unsure[0][2])

        class Odd(Lidarr):  # an answer that is not a list, or lists nobody
            def __call__(self, endpoint, *a, **k):
                return self.odd if endpoint == "artist" else super().__call__(endpoint, *a, **k)
        for Odd.odd in ([], {}, None):
            self.assertEqual(self.run_guard(Odd(tracks), tracks).links, [], Odd.odd)

    def test_every_artist_is_asked_only_when_a_clear_match_needs_it(self):
        self.put("Album (2001)/01 - Song.mp3")
        for title, unmapped, asks in (("Song", (), True), ("Song", [SONG], False), ("Other", (), False)):
            api = Lidarr([T(1, title, 200)], unmapped=unmapped)
            self.run_guard(api, api.tracks)
            self.assertEqual("artist" in api.asked, asks, (title, unmapped))

    def test_better_copy_in_no_list_beats_a_listed_one(self):
        self.put("Album (2001)/01 - Song.mp3")
        self.put("Album (2001)/01 - Song.flac")
        self.read = lambda path: F("", 200, "Song", lossless=path.endswith(".flac"))
        tracks = [T(1, "Song", 200)]
        self.assertEqual(links(self.run_guard(Lidarr(tracks, unmapped=[SONG]), tracks)),
                         {1: "Album (2001)/01 - Song.flac"})

    def test_errors_raise(self):
        tracks = [T(1, "Song", 200)]
        with self.assertRaises(dg.GuardError):
            self.run_guard(Lidarr(tracks, fail="trackfile"), tracks)
        self.put("Album (2001)/01 - Song.mp3")
        p = self.run_guard(Lidarr(tracks, unmapped=[SONG]), tracks)
        self.assertEqual(len(p.links), 1)
        with self.assertRaises(dg.GuardError):
            self.run_guard(Lidarr(tracks, fail="trackfile?unmapped"), tracks)
        for fail in ("command", "track?"):
            with self.assertRaises(dg.GuardError):
                dg.link(ALBUM, p, Lidarr(tracks, fail=fail), sleep=lambda s: None)

    def test_missing_library_is_an_error_but_a_new_artist_is_not(self):
        tracks = [T(1, "Song", 200)]
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(dg.GuardError):  # NAS not mounted
                dg.find(ALBUM, tracks, tracks, Lidarr(tracks), empty, read=self.read)
        new = {**ALBUM, "artist": {**ALBUM["artist"], "path": "/data/music/New"}}
        self.assertEqual(dg.find(new, tracks, tracks, Lidarr(tracks), self.root, read=self.read).links, [])
        with self.assertRaises(dg.GuardError):  # Lidarr has files there, we see no folder
            dg.find(new, tracks, tracks, Lidarr(tracks, ["/data/music/New/a.mp3"]), self.root, read=self.read)

    def test_unreadable_file_raises_damaged_file_does_not(self):
        self.put("Album (2001)/01 - Song.mp3")
        tracks = [T(1, "Song", 200)]

        def denied(path):
            raise PermissionError(path)
        with self.assertRaises(dg.GuardError):
            dg.find(ALBUM, tracks, tracks, Lidarr(tracks), self.root, read=denied)
        # the real reader on an empty "mp3": no length, so the title holds it as unsure
        p = dg.find(ALBUM, tracks, tracks, Lidarr(tracks), self.root)
        self.assertEqual((p.links, unsure(p)), ([], {1}))


def codec_title(path):
    return dg.name_title(path)[0]


class AuditTest(unittest.TestCase):
    def test_audit_never_deletes_a_linked_length(self):
        """Linked files are within TOLERANCE of MusicBrainz; the audit only deletes beyond 10 s."""
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../scripts/lidarr-ytdl-audit.py")
        spec = importlib.util.spec_from_file_location("audit", path)
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)
        for mb in (5, 30, 200):
            for off in (-dg.TOLERANCE, 0, dg.TOLERANCE):
                for yt in (0, 30, 900):
                    self.assertEqual(audit.decide(mb + off, mb, yt, 0.0)[0], "ok")


if __name__ == "__main__":
    unittest.main()
