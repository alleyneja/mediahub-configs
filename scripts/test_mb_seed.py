"""Tests for mb_seed.py. ffprobe is stubbed; no audio files or network needed."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mb_seed

VA = "89ad4ac3-39f7-470e-963a-56509c546377"
ALBUM = {
    "title": "Parang Lime",
    "artist_credits": [{"name": "Various Artists", "mbid": VA}],
    "types": ["album", "compilation"],
    "year": "2010",
    "sources": ["https://example.com/a?x=1&y=2", "https://example.org/b"],
    "needs_review": [],
    "tracks": [{"number": "1", "title": "Anisiedad", "length_ms": 301567,
                "artist_credits": [{"name": "La Divina Pastora"}]}],
}


def album(**changes):
    return {**copy.deepcopy(ALBUM), **changes}


class FormParser(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.tags, self.inputs = [], []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "input":
            self.inputs.append((attrs["name"], attrs["value"]))


class SeedFieldsTest(unittest.TestCase):
    def test_seed_fields(self):
        fields = mb_seed.seed_fields(album())
        for pair in [
            ("name", "Parang Lime"),
            ("type", "album"),
            ("type", "compilation"),
            ("events.0.date.year", "2010"),
            ("artist_credit.names.0.mbid", VA),
            ("artist_credit.names.0.name", "Various Artists"),
            ("mediums.0.track.0.name", "Anisiedad"),
            ("mediums.0.track.0.number", "1"),
            ("mediums.0.track.0.length", "301567"),
            ("mediums.0.track.0.artist_credit.names.0.name", "La Divina Pastora"),
        ]:
            self.assertIn(pair, fields)
        keys = [k for k, _ in fields]
        for absent in ("barcode", "status", "events.0.country",
                       "labels.0.name", "mediums.0.format"):
            self.assertNotIn(absent, keys)

    def test_optional_fields_and_join_phrase(self):
        fields = mb_seed.seed_fields(album(
            status="official", country="TT", label="RCRP", barcode="123",
            format="Digital Media",
            artist_credits=[{"name": "A", "join": " & "}, {"name": "B"}]))
        for pair in [
            ("status", "official"), ("events.0.country", "TT"),
            ("labels.0.name", "RCRP"), ("barcode", "123"),
            ("mediums.0.format", "Digital Media"),
            ("artist_credit.names.0.join_phrase", " & "),
            ("artist_credit.names.1.artist.name", "B"),
        ]:
            self.assertIn(pair, fields)

    def test_edit_note(self):
        note = dict(mb_seed.seed_fields(album()))["edit_note"]
        for url in ALBUM["sources"]:
            self.assertIn(url, note)
        self.assertIn("Claude (AI)", note)
        self.assertIn("reviewed", note)

    def test_no_sources_rejected(self):
        for sources in ([], None, [""], "https://example.com"):
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                mb_seed.seed_fields(album(sources=sources))

    def test_needs_review_blocks_page(self):
        with self.assertRaisesRegex(ValueError, "split me"):
            mb_seed.seed_fields(album(needs_review=["split me"]))

    def test_missing_title_or_tracks_rejected(self):
        for change in ({"title": ""}, {"tracks": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                mb_seed.seed_fields(album(**change))

    def test_missing_join_rejected(self):
        two = [{"name": "A"}, {"name": "B"}]
        track = {"title": "T", "artist_credits": two}
        for change in ({"artist_credits": two}, {"tracks": [track]},
                       {"artist_credits": [{"name": "A", "join": ""},
                                           {"name": "B"}]}):
            with self.subTest(change=change), \
                    self.assertRaisesRegex(ValueError, "join"):
                mb_seed.seed_fields(album(**change))

    def test_every_track_needs_a_title(self):
        good = {"title": "T"}
        for bad in ({}, {"title": ""}, {"title": "  "}, {"title": 5}, "T"):
            with self.subTest(bad=bad), \
                    self.assertRaisesRegex(ValueError, "title"):
                mb_seed.seed_fields(album(tracks=[good, bad, good]))

    def test_types_must_be_a_list_of_strings(self):
        for types in ("album", {"album": 1}, [1]):
            with self.subTest(types=types), \
                    self.assertRaisesRegex(ValueError, "types"):
                mb_seed.seed_fields(album(types=types))

    def test_non_string_credit_values_rejected(self):
        for credits in ([{"name": 5}], [{"name": "A", "mbid": ["x"]}],
                        [{"name": "A", "join": 1}, {"name": "B"}],
                        ["A"], "A", {"name": "A"}):
            for change in ({"artist_credits": credits},
                           {"tracks": [{"title": "T",
                                        "artist_credits": credits}]}):
                with self.subTest(change=change), \
                        self.assertRaisesRegex(ValueError, "artist_credits"):
                    mb_seed.seed_fields(album(**change))


class PageTest(unittest.TestCase):
    def test_escaping(self):
        title = 'A "B" & <C> é'
        page = mb_seed.render_page(
            mb_seed.seed_fields(album(title=title)), title)
        self.assertIn(("name", title), FormParser(page).inputs)
        self.assertNotIn("<C>", page)

    def test_fields_round_trip(self):
        fields = mb_seed.seed_fields(album())
        self.assertEqual(
            FormParser(mb_seed.render_page(fields, "t")).inputs, fields)

    def test_no_autosubmit(self):
        page = mb_seed.render_page(mb_seed.seed_fields(album()), "t")
        tags = FormParser(page).tags
        form = dict(tags)["form"]
        self.assertEqual(form["action"], "https://musicbrainz.org/release/add")
        self.assertEqual(form["method"], "post")
        self.assertEqual(form["enctype"], "multipart/form-data")
        self.assertEqual(form["accept-charset"], "utf-8")
        self.assertIn(("button", {"type": "submit"}), tags)
        self.assertNotIn("<script", page.lower())


def tags(number, **extra):
    base = {"title": f"Song {number}", "artist": f"Artist {number}",
            "album": "The Album", "date": "2010", "track": str(number)}
    base.update(extra)
    return {k: v for k, v in base.items() if v is not None}


class DraftTest(unittest.TestCase):
    def draft(self, files, parent="Various Artists", durations=None,
              streams=None):
        """files: {filename: tag dict}. streams: added to every probe."""
        def fake_run(cmd, **kwargs):
            name = Path(cmd[-1]).name
            data = {"format": {"tags": files[name]}}
            if streams:
                data["streams"] = streams
            duration = (durations or {}).get(name, "301.567007")
            if duration:
                data["format"]["duration"] = duration
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data), "")

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / parent / "The Album (2010)"
            folder.mkdir(parents=True)
            for name in [*files, "cover.jpg"]:
                (folder / name).touch()
            with mock.patch.object(mb_seed.subprocess, "run", fake_run):
                return mb_seed.draft(folder)

    def assertFlagged(self, result, text):
        self.assertTrue(any(text in item for item in result["needs_review"]),
                        f"{text!r} not in {result['needs_review']}")

    def test_draft_order_and_flags(self):
        files = {f"{n:02}.m4a": tags(n) for n in range(1, 10)}
        files["a.m4a"] = tags(10, artist="Sotero, Domingo Gomez")
        files["00.m4a"] = files.pop("02.m4a")
        result = self.draft(files)
        self.assertEqual([t["number"] for t in result["tracks"]],
                         [str(n) for n in range(1, 11)])
        self.assertFlagged(result, "Sotero, Domingo Gomez")
        self.assertEqual(len(result["needs_review"]), 2)  # plus the year
        self.assertEqual(result["tracks"][9]["artist_credits"],
                         [{"name": "Sotero, Domingo Gomez"}])

    def test_various_artists_values(self):
        result = self.draft({"1.m4a": tags(1, album_artist="Various Artists")})
        self.assertEqual(len(result["needs_review"]), 1)
        self.assertFlagged(result, "year 2010")
        self.assertEqual({**result, "needs_review": []}, {
            "title": "The Album",
            "artist_credits": [{"name": "Various Artists", "mbid": VA}],
            "types": ["album", "compilation"],
            "year": "2010",
            "sources": [],
            "needs_review": [],
            "tracks": [{"number": "1", "title": "Song 1", "length_ms": 301567,
                        "artist_credits": [{"name": "Artist 1"}]}],
        })

    def test_single_artist_folder_has_no_guessed_types(self):
        result = self.draft({"1.flac": {k.upper(): v for k, v in
                                        tags(1, artist="Solo").items()}},
                            parent="Solo")
        self.assertEqual(result["artist_credits"], [{"name": "Solo"}])
        self.assertNotIn("types", result)
        self.assertEqual(len(result["needs_review"]), 1)  # the year

    def test_missing_tags_flagged_not_invented(self):
        result = self.draft(
            {"x.m4a": {}}, parent="Someone", durations={"x.m4a": None})
        self.assertNotIn("title", result)
        self.assertNotIn("year", result)
        self.assertNotIn("artist_credits", result)
        self.assertEqual(result["tracks"], [{}])
        for text in ("album tag", "date tag", "release artist", "no title",
                     "no artist", "no track number", "no duration"):
            self.assertFlagged(result, text)

    def test_disagreeing_tags_flagged_and_omitted(self):
        result = self.draft({"1.m4a": tags(1),
                             "2.m4a": tags(2, album="Other", date="2011")})
        self.assertNotIn("title", result)
        self.assertNotIn("year", result)
        self.assertFlagged(result, "album tag")
        self.assertFlagged(result, "date tag")

    def test_incomplete_tracklist_flagged(self):
        for files in ({"1.m4a": tags(1), "3.m4a": tags(3)},
                      {"1.m4a": tags(1, track="1/2")}):
            with self.subTest(files=list(files)):
                self.assertFlagged(self.draft(files), "track numbers")

    def test_multi_disc_refused(self):
        with self.assertRaisesRegex(ValueError, "disc"):
            self.draft({"1.m4a": tags(1, disc="2/2")})

    def test_disc_total_above_one_refused(self):
        for extra in ({"disc": "1/2"}, {"disctotal": "2"},
                      {"totaldiscs": "3"}, {"disc": "1", "DISCTOTAL": "2"}):
            with self.subTest(extra=extra), \
                    self.assertRaisesRegex(ValueError, "disc"):
                self.draft({"1.m4a": tags(1, **extra)})

    def test_single_disc_totals_accepted(self):
        result = self.draft({"1.m4a": tags(1, disc="1/1", disctotal="1")})
        self.assertEqual(len(result["tracks"]), 1)

    def test_only_audio_stream_tags_used(self):
        cover = {"codec_type": "video", "tags": {"title": "Cover"}}
        audio = {"codec_type": "audio", "tags": {"title": "From audio"}}
        files = {"1.ogg": tags(1, title=None)}
        result = self.draft(files, streams=[audio, cover])
        self.assertEqual(result["tracks"][0]["title"], "From audio")
        result = self.draft(files, streams=[cover])
        self.assertNotIn("title", result["tracks"][0])

    def test_probe_command(self):
        done = subprocess.CompletedProcess([], 0, "{}", "")
        with mock.patch.object(mb_seed.subprocess, "run",
                               return_value=done) as run:
            mb_seed.probe("x.m4a")
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")
        self.assertIn("stream=codec_type", " ".join(run.call_args.args[0]))

    def test_combined_artist_words_flagged(self):
        for joiner in (" and ", " y ", " x ", " + ", " vs ", " vs. ",
                       " with ", " X "):
            name = f"Ana{joiner}Beto"
            with self.subTest(joiner=joiner):
                self.assertFlagged(
                    self.draft({"1.m4a": tags(1, artist=name)}), repr(name))

    def test_words_inside_names_not_flagged(self):
        result = self.draft(
            {"1.m4a": tags(1, artist="Andy Yancey Xavier Withers")})
        self.assertEqual(len(result["needs_review"]), 1)  # the year

    def test_no_audio_refused(self):
        with self.assertRaises(ValueError):
            self.draft({})


class CliTest(unittest.TestCase):
    def test_page_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "album.json", Path(tmp) / "page.html"
            src.write_text(json.dumps(ALBUM), encoding="utf-8")
            mb_seed.main(["page", str(src), "-o", str(out)])
            self.assertIn(("name", "Parang Lime"),
                          FormParser(out.read_text(encoding="utf-8")).inputs)
            out.unlink()
            src.write_text(json.dumps(album(sources=[])), encoding="utf-8")
            with self.assertRaises(SystemExit) as caught:
                mb_seed.main(["page", str(src), "-o", str(out)])
            self.assertIn("sources", str(caught.exception))
            self.assertFalse(out.exists())

    def test_draft_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "album.json"
            out.write_text("researched", encoding="utf-8")
            with mock.patch.object(mb_seed, "draft",
                                   return_value={"needs_review": []}):
                with self.assertRaises(SystemExit) as caught:
                    mb_seed.main(["draft", tmp, "-o", str(out)])
            self.assertIn("exists", str(caught.exception))
            self.assertEqual(out.read_text(encoding="utf-8"), "researched")


if __name__ == "__main__":
    unittest.main()
