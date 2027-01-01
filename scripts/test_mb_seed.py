"""Tests for mb_seed.py. ffprobe is stubbed; no audio files or network needed."""
import contextlib
import copy
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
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
    "new_artists": {"La Divina Pastora": {
        "sort_name": "Divina Pastora, La",
        "disambiguation": "Trinidad parang"}},
    "tracks": [{"number": "1", "title": "Anisiedad", "length_ms": 301567,
                "artist_credits": [{"name": "La Divina Pastora"}]}],
}


def album(**changes):
    return {**copy.deepcopy(ALBUM), **changes}


def ago(**delta):
    now = datetime.datetime.now(datetime.timezone.utc)
    return (now - datetime.timedelta(**delta)).isoformat()


def checked(data, result="clear", **age):
    return {**data, "check": {"result": result, "time": ago(**age),
                              "hash": mb_seed.album_hash(data)}}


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


PALMA = {"sort_name": "Divina Pastora, La",
         "disambiguation": "Trinidad parang"}


def links(page):
    return [(attrs, dict(urllib.parse.parse_qsl(
                urllib.parse.urlsplit(attrs["href"]).query)))
            for tag, attrs in FormParser(page).tags if tag == "a"]


class ArtistLinkTest(unittest.TestCase):
    def data(self, names, new_artists, **changes):
        tracks = [{"title": "T", "artist_credits": [{"name": n}]}
                  for n in names]
        return album(tracks=tracks, new_artists=new_artists, **changes)

    def page(self, data):
        return mb_seed.render_page(mb_seed.seed_fields(data), data["title"],
                                   *mb_seed.new_artist_links(data))

    def test_one_prefilled_link_per_unlinked_credit(self):
        data = self.data(["La Divina Pastora", "La Divina Pastora"],
                         {"La Divina Pastora": PALMA}, barcode="602707860088")
        page = self.page(data)
        [(attrs, query)] = links(page)  # Various Artists has an mbid
        self.assertTrue(attrs["href"].startswith(
            "https://musicbrainz.org/artist/create?"))
        self.assertEqual(attrs["target"], "_blank")
        note = query.pop("edit-artist.edit_note")
        self.assertEqual(query, {
            "edit-artist.name": "La Divina Pastora",
            "edit-artist.sort_name": "Divina Pastora, La",
            "edit-artist.comment": "Trinidad parang"})
        for text in ("Parang Lime", "602707860088", "Claude (AI)",
                     "reviewed", *ALBUM["sources"]):
            self.assertIn(text, note)
        self.assertLess(page.index("/artist/create"), page.index("<form"))
        self.assertIn("Create these artists first", page)
        self.assertNotIn("<script", page)

    def test_type(self):
        data = self.data(["A"], {"A": {**PALMA, "type": "group"}})
        [(_, query)] = links(self.page(data))
        self.assertEqual(query["edit-artist.type_id"], "2")
        with self.assertRaisesRegex(ValueError, "type"):
            self.page(self.data(["A"], {"A": {**PALMA, "type": "band"}}))

    def query(self, **extra):
        [(_, query)] = links(self.page(
            self.data(["A"], {"A": {**PALMA, **extra}})))
        return query

    def test_area_gender_and_begin_year(self):
        query = self.query(type="person", area="Trinidad and Tobago",
                           gender="female", begin_year=1950)
        self.assertEqual(query["edit-artist.type_id"], "1")
        self.assertEqual(query["edit-artist.area.name"],
                         "Trinidad and Tobago")
        self.assertEqual(query["edit-artist.gender_id"], "2")
        self.assertEqual(query["edit-artist.period.begin_date.year"], "1950")

    def test_every_gender_id(self):
        for gender, number in (("male", "1"), ("female", "2"),
                               ("other", "3"), ("non-binary", "5")):
            query = self.query(type="person", gender=gender)
            self.assertEqual(query["edit-artist.gender_id"], number)

    def test_unknown_details_are_left_out(self):
        query = self.query()
        for key in ("area.name", "gender_id", "period.begin_date.year"):
            self.assertNotIn(f"edit-artist.{key}", query)

    def test_gender_only_for_a_person(self):
        for extra in ({}, {"type": "group"}):
            with self.assertRaisesRegex(ValueError, "gender"):
                self.query(gender="male", **extra)
        with self.assertRaisesRegex(ValueError, "gender"):
            self.query(type="person", gender="woman")

    def test_bad_detail_values_rejected(self):
        for year in ("1950", True, 1950.0, 0, 10000):
            with self.assertRaisesRegex(ValueError, "begin_year"):
                self.query(begin_year=year)
        with self.assertRaisesRegex(ValueError, "text"):
            self.query(area=780)

    def test_page_says_to_pick_the_area_from_the_list(self):
        hint = "pick the Area from the dropdown list"
        for area, shown in (({"area": "Venezuela"}, True), ({}, False)):
            page = self.page(self.data(["A"], {"A": {**PALMA, **area}}))
            self.assertEqual(hint in " ".join(page.split()), shown)

    def test_missing_sort_name_is_an_error(self):
        for new in ({}, {"A": {"disambiguation": "x"}}):
            with self.assertRaisesRegex(ValueError, "sort_name"):
                self.page(self.data(["A"], new))

    def test_mistyped_entry_key_rejected(self):
        with self.assertRaisesRegex(ValueError, "disambig"):
            self.page(self.data(["A"], {"A": {"sort_name": "A",
                                             "disambig": "x"}}))

    def test_credit_as_gives_a_note_instead_of_a_link(self):
        data = self.data(["Sotero", "Sotero Gomez"], {
            "Sotero": {"credit_as": "Sotero Gomez"},
            "Sotero Gomez": {"sort_name": "Gomez, Sotero",
                             "disambiguation": "Trinidad parang"}})
        page = self.page(data)
        [(_, query)] = links(page)
        self.assertEqual(query["edit-artist.name"], "Sotero Gomez")
        self.assertIn("probably, but not provenly, the same", page)

    def test_credit_as_must_name_a_linked_entry(self):
        with self.assertRaisesRegex(ValueError, "credit_as"):
            self.page(self.data(["A"], {"A": {"credit_as": "Nobody"}}))

    def test_no_unlinked_artists_no_section(self):
        data = album(tracks=[{"title": "T"}])
        self.assertNotIn("Create these artists", self.page(data))


class CliTest(unittest.TestCase):
    def test_page_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "album.json", Path(tmp) / "page.html"
            src.write_text(json.dumps(checked(ALBUM)), encoding="utf-8")
            mb_seed.main(["page", str(src), "-o", str(out)])
            self.assertIn("/artist/create?", out.read_text(encoding="utf-8"))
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


class PublishTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.src = self.tmp / "album.json"
        self.folder = self.tmp / "config" / "mb"
        env = mock.patch.dict("os.environ",
                              {"MB_PUBLISH_DIR": str(self.folder)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.umask, os.umask(0o077))

    def publish(self, data, *extra):
        self.src.write_text(json.dumps(data), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            mb_seed.main(["page", str(self.src), "--publish", *extra])

    def names(self):
        return sorted(path.name for path in self.folder.iterdir())

    def index(self):
        return (self.folder / "index.html").read_text(encoding="utf-8")

    def test_publishes_page_and_index_readable_by_caddy(self):
        self.publish(checked(album()))
        self.assertEqual(self.names(), ["index.html", "parang-lime.html"])
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o755)
        for path in self.folder.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(links(self.index())[0][0]["href"], "parang-lime.html")
        self.assertIn(">Parang Lime</a>", self.index())

    def test_index_lists_every_page_with_titles_escaped(self):
        self.publish(checked(album()))
        self.publish(checked(album(title='<b>"Soca" & Parang')))
        self.publish(checked(album()))  # again: replaced, not listed twice
        self.assertEqual([a["href"] for a, _ in links(self.index())],
                         ["b-soca-parang.html", "parang-lime.html"])
        self.assertIn("&lt;b&gt;&quot;Soca&quot; &amp; Parang</a>",
                      self.index())
        self.assertNotIn("<b>", self.index())

    def test_slug_cannot_escape_or_replace_the_index(self):
        for title, slug in (("../../etc/passwd", "etc-passwd"),
                            ("Index", "index-album"),
                            ("Ni\u00f1o: Vol. 2", "nino-vol-2")):
            self.assertEqual(mb_seed.slug(title), slug)
        self.assertRegex(mb_seed.slug("\u6771\u4eac"), r"^album-[0-9a-f]{8}$")
        self.assertNotEqual(mb_seed.slug("\u6771"), mb_seed.slug("\u4eac"))
        self.assertLessEqual(len(mb_seed.slug("a" * 500)), 80)

    def test_same_gates_as_page(self):
        for data in (album(), checked(album(), hours=25),
                     checked(album(needs_review=["year"]))):
            with self.assertRaises(SystemExit):
                self.publish(data)
        self.assertFalse(self.folder.exists())
        self.publish(album(), "--force")
        self.assertIn("parang-lime.html", self.names())

    def test_output_also_written_if_asked(self):
        out = self.tmp / "copy.html"
        self.publish(checked(album()), "-o", str(out))
        self.assertEqual(out.read_bytes(),
                         (self.folder / "parang-lime.html").read_bytes())

    def test_page_needs_output_or_publish(self):
        self.src.write_text(json.dumps(checked(album())), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                mb_seed.main(["page", str(self.src)])

    def test_failed_write_keeps_the_old_page(self):
        self.publish(checked(album()))
        before = (self.folder / "parang-lime.html").read_bytes()
        with mock.patch("os.replace", side_effect=OSError("full")):
            with self.assertRaises(SystemExit):
                self.publish(checked(album(year="2011")))
        self.assertEqual((self.folder / "parang-lime.html").read_bytes(),
                         before)
        self.assertEqual(self.names(), ["index.html", "parang-lime.html"])


class BlankCreditTest(unittest.TestCase):
    def assertRejected(self, credits, message):
        for change in ({"artist_credits": credits},
                       {"tracks": [{"title": "T", "artist_credits": credits}]}):
            with self.subTest(change=change), \
                    self.assertRaisesRegex(ValueError, message):
                mb_seed.seed_fields(album(**change))

    def test_credit_needs_a_name_or_mbid(self):
        for credit in ({}, {"name": ""}, {"name": "  "}, {"mbid": " "},
                       {"join": " & "}):
            self.assertRejected([credit], "name or an mbid")

    def test_blank_join_rejected(self):
        self.assertRejected([{"name": "A", "join": "  "}, {"name": "B"}],
                            "join")

    def test_mbid_alone_accepted(self):
        fields = mb_seed.seed_fields(album(artist_credits=[{"mbid": VA,
                                                            "name": " "}]))
        self.assertIn(("artist_credit.names.0.mbid", VA), fields)
        self.assertNotIn(("artist_credit.names.0.name", " "), fields)


def listing(entity, *items, count=None):
    return {entity + "s": list(items),
            "count": len(items) if count is None else count}


EMPTY = {entity: listing(entity)
         for entity in ("artist", "release-group", "release")}
RG = "11111111-1111-1111-1111-111111111111"
RELEASE = "22222222-2222-2222-2222-222222222222"
KEY = "not-a-real-key"


def http_error(code, body=b'{"error": "busy"}'):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body))


class Net(unittest.TestCase):
    """Fake urlopen and clock. self.reply(url) returns data or an exception."""

    def setUp(self):
        self.now, self.requests, self.times = 1000.0, [], []
        self.answers = dict(EMPTY)

        def sleep(seconds):
            self.now += seconds

        def urlopen(request, timeout=None):
            self.assertTrue(timeout)
            self.requests.append(request)
            self.times.append(self.now)
            data = self.reply(request.full_url)
            if isinstance(data, Exception):
                raise data
            if not isinstance(data, bytes):
                data = json.dumps(data).encode()
            return io.BytesIO(data)

        for target, name, fake in (
                (mb_seed.urllib.request, "urlopen", urlopen),
                (mb_seed.time, "monotonic", lambda: self.now),
                (mb_seed.time, "sleep", sleep)):
            patcher = mock.patch.object(target, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def reply(self, url):
        entity = urllib.parse.urlsplit(url).path.split("/")[3]
        return self.answers[entity]

    def searched(self, entity):
        return [urllib.parse.parse_qs(urllib.parse.urlsplit(r.full_url).query)
                ["query"][0] for r in self.requests
                if f"/ws/2/{entity}?" in r.full_url]


class SearchTest(Net):
    def test_busy_or_broken_is_unknown_after_three_tries(self):
        for failure in (http_error(503), {"error": "currently busy"},
                        urllib.error.URLError("down"), TimeoutError(),
                        b"<html>", {}, []):
            with self.subTest(failure=failure):
                self.requests.clear()
                self.answers["release"] = failure
                self.assertIsNone(mb_seed.mb_search("release", "x"))
                self.assertEqual(len(self.requests), 3)

    def test_recovers_on_retry(self):
        replies = [http_error(503), listing("release", {"title": "A"})]
        self.reply = lambda url: replies.pop(0)
        self.assertEqual(mb_seed.mb_search("release", "x"), [{"title": "A"}])

    def test_request(self):
        mb_seed.mb_search("release-group", 'releasegroup:"A & B"')
        request = self.requests[0]
        self.assertTrue(request.full_url.startswith(
            "https://musicbrainz.org/ws/2/release-group?"))
        self.assertIn("fmt=json", request.full_url)
        self.assertEqual(
            request.get_header("User-agent"),
            "mediahub-mb-seed/0.1 "
            "(https://github.com/alleyneja/mediahub-configs)")

    def test_retries_back_off(self):
        self.answers["release"] = http_error(503)
        mb_seed.mb_search("release", "x")
        self.assertEqual(
            [b - a for a, b in zip(self.times, self.times[1:])], [2, 4])

    def test_calls_spaced_a_second_apart(self):
        self.answers["release"] = http_error(503)
        mb_seed.mb_search("release", "x")
        mb_seed.mb_search("artist", "x")
        gaps = [b - a for a, b in zip(self.times, self.times[1:])]
        self.assertEqual(len(gaps), 3)
        self.assertTrue(all(gap >= 1 for gap in gaps), gaps)


def found(entity, title, **extra):
    return listing(entity, {"id": RG, "title": title, **extra})


class CheckTest(Net):
    def test_empty_results_are_clear(self):
        self.assertEqual(mb_seed.check(album()), "clear")
        self.assertTrue(self.searched("release-group"))
        self.assertTrue(self.searched("release"))
        self.assertEqual(len(self.searched("artist")), 1)  # La Divina Pastora

    def test_matching_release_group_or_release(self):
        for entity in ("release-group", "release"):
            with self.subTest(entity=entity):
                self.answers = {**EMPTY,
                                entity: found(entity, "Parang Lime")}
                self.assertEqual(mb_seed.check(album()), "possible-duplicate")
                self.assertIn(f"/{entity}/{RG}", self.output.getvalue())

    def test_titles_tolerate_case_punctuation_and_subtitles(self):
        for ours, theirs in (
                ("Parang Lime", "PARANG-LIME!"),
                ("Don't Stop", "Dont stop"),
                ("Don\u2019t Stop", "Don't Stop"),
                ("Rock & Roll", "rock and roll"),
                ("Navidad en Espa\u00f1a", "Navidad en Espana"),
                ("Parang Lime", "Parang Lime: Latin Folk Music"),
                ("Parang Lime - Latin Folk Music", "Parang Lime"),
                ("Parang Lime (Remastered)", "Parang Lime"),
                ("!!!", "!!!")):
            with self.subTest(ours=ours, theirs=theirs):
                self.answers["release-group"] = found("release-group", theirs)
                self.assertEqual(mb_seed.check(album(title=ours)),
                                 "possible-duplicate")

    def test_other_titles_do_not_match(self):
        self.answers["release-group"] = found("release-group",
                                              "Parang Limeade")
        self.assertEqual(mb_seed.check(album()), "clear")

    def test_different_volume_numbers_are_different_releases(self):
        series = "Strictly Parang: The Best of Trinidad Parang, "
        for ours, theirs in (
                ("Vol 2", "Vol 1"),
                ("Vol. 2", "Volume 1"),
                ("Vol.2", "VOL.1"),
                ("Vol III", "Vol. 4"),
                ("Volume IX", "Vol XI")):
            with self.subTest(ours=ours, theirs=theirs):
                self.answers["release-group"] = found("release-group",
                                                      series + theirs)
                self.assertEqual(mb_seed.check(album(title=series + ours)),
                                 "clear")

    def test_same_or_unreadable_volume_numbers_still_match(self):
        for ours, theirs in (
                ("Vol 2", "Vol. 2"),
                ("Vol III", "Vol. 3"),
                ("Vol III", "Volume 3"),
                ("Vol 02", "Vol 2"),
                ("Vol 2", ""),
                ("", "Vol 2"),
                ("Vol 2", "Vol Two"),
                ("Vol 2", "Vol 1 & 2"),
                ("Vol 2", "Vol. 1-3"),
                ("Vol 2", "Vol 1.5"),
                ("Vol 2", "Vol IIII"),
                ("Vol 2", "Volvic"),
                ("Vol 2", "Volume Mix")):
            with self.subTest(ours=ours, theirs=theirs):
                self.answers["release-group"] = found("release-group",
                                                      f"Parang: {theirs}")
                self.assertEqual(
                    mb_seed.check(album(title=f"Parang: {ours}")),
                    "possible-duplicate")

    def test_barcode_match_ignores_volume_numbers(self):
        self.answers["release"] = found("release", "Parang, Vol 1")
        self.assertEqual(mb_seed.check(album(title="Parang, Vol 2",
                                             barcode="012345678905")),
                         "possible-duplicate")

    def test_searches_the_main_title_and_escapes_quotes(self):
        mb_seed.check(album(title='A "B": Subtitle'))
        self.assertEqual(self.searched("release"), ['release:"A \\"B\\""'])

    def test_various_artists_is_not_searched(self):
        for credit in ({"name": "Various Artists", "mbid": VA},
                       {"name": "various artists"}):
            with self.subTest(credit=credit):
                self.requests.clear()
                mb_seed.check(album(artist_credits=[credit], tracks=[
                    {"title": "T"}]))
                self.assertEqual(self.searched("artist"), [])

    def test_existing_artist_without_mbid(self):
        self.answers["artist"] = listing("artist", {
            "id": RG, "name": "Other",
            "aliases": [{"name": "la divina pastora"}]})
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")
        self.assertIn(f"/artist/{RG}", self.output.getvalue())
        # Linking the artist by mbid settles it.
        linked = album()
        linked["tracks"][0]["artist_credits"][0]["mbid"] = RG
        self.assertEqual(mb_seed.check(linked), "clear")

    def test_partial_artist_name_does_not_match(self):
        self.answers["artist"] = listing("artist",
                                         {"id": RG, "name": "Pastora"})
        self.assertEqual(mb_seed.check(album()), "clear")

    def test_any_failed_search_is_unknown(self):
        for entity in EMPTY:
            with self.subTest(entity=entity):
                self.answers = {**EMPTY, entity: {"error": "busy"}}
                self.assertEqual(mb_seed.check(album()), "unknown")

    def test_match_wins_over_failed_search(self):
        self.answers["release"] = http_error(503)
        self.answers["release-group"] = found("release-group", "Parang Lime")
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")

    def test_bad_album_rejected(self):
        for change in ({"title": " "}, {"artist_credits": [{}]},
                       {"tracks": ["T"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                mb_seed.check(album(**change))


class CheckCliTest(Net):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "album.json"
        self.out = Path(tmp.name) / "page.html"
        self.src.write_text(json.dumps(ALBUM), encoding="utf-8")

    def page(self, *extra):
        mb_seed.main(["page", str(self.src), "-o", str(self.out), *extra])

    def assertRefused(self):
        with self.assertRaises(SystemExit) as caught:
            self.page()
        self.assertIn("check", str(caught.exception))
        self.assertFalse(self.out.exists())

    def load(self):
        return json.loads(self.src.read_text(encoding="utf-8"))

    def test_check_stores_result_and_page_accepts_it(self):
        self.assertRefused()
        mb_seed.main(["check", str(self.src)])
        stored = self.load()
        saved = stored.pop("check")
        self.assertEqual(saved["result"], "clear")
        self.assertLess(saved["time"], ago(seconds=-1))
        self.assertGreater(saved["time"], ago(minutes=1))
        self.assertEqual(stored, ALBUM)
        self.page()
        self.assertTrue(self.out.exists())
        # Checking again does not change the hash.
        first = self.load()["check"]["hash"]
        mb_seed.main(["check", str(self.src)])
        self.assertEqual(self.load()["check"]["hash"], first)

    def test_edit_after_check_refused(self):
        mb_seed.main(["check", str(self.src)])
        self.src.write_text(json.dumps({**self.load(), "title": "Other"}),
                            encoding="utf-8")
        self.assertRefused()

    def test_not_clear_refused_unless_forced(self):
        for answer in (found("release", "Parang Lime"), {"error": "busy"}):
            with self.subTest(answer=answer):
                self.answers["release"] = answer
                with self.assertRaises(SystemExit) as caught:
                    mb_seed.main(["check", str(self.src)])
                self.assertNotIn(caught.exception.code, (0, None))
                self.assertRefused()
        self.page("--force")
        self.assertTrue(self.out.exists())

    def test_old_check_refused_unless_forced(self):
        self.src.write_text(json.dumps(checked(ALBUM, hours=25)),
                            encoding="utf-8")
        self.assertRefused()
        self.page("--force")
        self.assertTrue(self.out.exists())

    def test_force_does_not_skip_validation(self):
        self.src.write_text(json.dumps(album(sources=[])), encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.page("--force")

    def test_malformed_stored_check_refused(self):
        self.src.write_text(json.dumps(album(check="clear")),
                            encoding="utf-8")
        self.assertRefused()


class QueryTest(Net):
    OWN = [{"name": "The Band", "mbid": RG, "join": " & "},
           {"name": "Solo"}]

    def test_queries_are_narrowed_by_artist(self):
        mb_seed.check(album(title="Songs", artist_credits=self.OWN,
                            tracks=[]))
        scope = f'(arid:{RG} OR artist:"Solo")'
        self.assertEqual(
            self.searched("release-group"),
            ['releasegroup:"Songs"', f'releasegroup:"Songs" AND {scope}',
             scope])
        self.assertEqual(self.searched("release"),
                         ['release:"Songs"', f'release:"Songs" AND {scope}'])
        self.assertEqual(self.searched("artist"),
                         ['artist:"Solo" OR alias:"Solo"'])

    def test_various_artists_queries(self):
        mb_seed.check(album(title="Don't Stop: Vol. 1", tracks=[]))
        self.assertEqual(self.searched("release-group"),
                         ['releasegroup:"Don\'t Stop"',
                          f"releasegroup:(don stop) AND arid:{VA}"])
        self.assertEqual(self.searched("release"), ['release:"Don\'t Stop"'])

    def test_artist_listing_catches_what_the_title_search_missed(self):
        def reply(url):
            query = urllib.parse.unquote_plus(url)
            if "release-group?" in url and "releasegroup:" not in query:
                return found("release-group", "Dont Stop")
            return self.answers[url.split("/ws/2/")[1].split("?")[0]]
        self.reply = reply
        self.assertEqual(mb_seed.check(album(
            title="Don\u2019t Stop", artist_credits=[{"mbid": RG}],
            tracks=[])), "possible-duplicate")

    def test_same_title_under_another_artist_is_found(self):
        for entity, field in (("release-group", "releasegroup"),
                              ("release", "release")):
            with self.subTest(entity=entity):
                def reply(url):
                    query = urllib.parse.parse_qs(
                        urllib.parse.urlsplit(url).query)["query"][0]
                    if query == f'{field}:"Songs"':
                        return found(entity, "Songs")
                    return self.answers[url.split("/ws/2/")[1].split("?")[0]]
                self.reply = reply
                self.assertEqual(mb_seed.check(album(
                    title="Songs", artist_credits=self.OWN, tracks=[])),
                    "possible-duplicate")

    def test_looser_various_artists_query_can_find_a_match(self):
        def reply(url):
            if "releasegroup%3A%28" in url:
                return listing("release-group",
                               {"id": RG, "title": "Parang Lime!"}, count=900)
            return self.answers[url.split("/ws/2/")[1].split("?")[0]]
        self.reply = reply
        self.assertEqual(mb_seed.check(album(tracks=[])),
                         "possible-duplicate")
        self.assertIn("only the first page", self.output.getvalue())

    def test_looser_query_truncated_without_a_match_says_so(self):
        def reply(url):
            if "releasegroup%3A%28" in url:
                return listing("release-group",
                               {"id": RG, "title": "Other"}, count=900)
            return self.answers[url.split("/ws/2/")[1].split("?")[0]]
        self.reply = reply
        self.assertEqual(mb_seed.check(album(tracks=[])), "clear")
        self.assertIn("only the first page", self.output.getvalue())

    def test_barcode_hit_is_a_duplicate_whatever_its_title(self):
        def reply(url):
            if "barcode" in url:
                return found("release", "Something Else")
            return self.answers[url.split("/ws/2/")[1].split("?")[0]]
        self.reply = reply
        self.assertEqual(mb_seed.check(album(barcode="0 12345-67890 5")),
                         "possible-duplicate")
        self.assertIn("barcode:012345678905 OR barcode:0012345678905",
                      self.searched("release"))

    def test_barcode_query(self):
        for barcode, query in (
                ("5012345678900", "barcode:5012345678900"),
                ("0012345678905",
                 "barcode:0012345678905 OR barcode:012345678905")):
            with self.subTest(barcode=barcode):
                self.requests.clear()
                self.assertEqual(mb_seed.check(album(barcode=barcode)),
                                 "clear")
                self.assertIn(query, self.searched("release"))

    def test_failed_barcode_search_is_unknown(self):
        def reply(url):
            if "barcode" in url:
                return http_error(503)
            return self.answers[url.split("/ws/2/")[1].split("?")[0]]
        self.reply = reply
        self.assertEqual(mb_seed.check(album(barcode="5012345678900")),
                         "unknown")

    def test_barcode_without_digits_rejected(self):
        with self.assertRaisesRegex(ValueError, "barcode"):
            mb_seed.check(album(barcode="n/a"))

    def test_leading_the_ignored_for_artists(self):
        for ours, theirs in (("The Serenaders", "Serenaders"),
                             ("Serenaders", "The Serenaders")):
            with self.subTest(ours=ours):
                self.requests.clear()
                self.answers["artist"] = listing("artist",
                                                 {"id": RG, "name": theirs})
                result = mb_seed.check(album(tracks=[
                    {"title": "T", "artist_credits": [{"name": ours}]}]))
                self.assertEqual(result, "possible-duplicate")
                self.assertEqual(self.searched("artist"),
                                 ['artist:"Serenaders" OR alias:"Serenaders"'])

    def test_unreadable_results_are_unknown(self):
        for entity, item in (
                ("release-group", None), ("release-group", "x"),
                ("release-group", {"title": None}), ("release", {}),
                ("artist", 5), ("artist", {"name": None}),
                ("artist", {"name": "A", "aliases": ["x"]})):
            with self.subTest(entity=entity, item=item):
                self.answers = {**EMPTY, entity: listing(entity, item)}
                self.assertEqual(mb_seed.check(album()), "unknown")

    def test_odd_artist_credit_on_a_match_does_not_crash(self):
        self.answers["release"] = found(
            "release", "Parang Lime",
            **{"artist-credit": [None, {"name": None}]})
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")


class PagingTest(Net):
    def pages(self, total, match_at=None):
        def reply(url):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            entity = url.split("/ws/2/")[1].split("?")[0]
            if entity != "release" or "barcode" in query["query"][0]:
                return self.answers[entity]
            offset = int(query.get("offset", ["0"])[0])
            items = [{"id": RG, "title": "Parang Lime" if n == match_at
                      else f"Other {n}"}
                     for n in range(offset, min(total, offset + 100))]
            return listing("release", *items, count=total)
        self.reply = reply

    def offsets(self):
        return [urllib.parse.parse_qs(urllib.parse.urlsplit(
            r.full_url).query).get("offset", ["0"])[0]
            for r in self.requests if "/ws/2/release?" in r.full_url]

    def test_reads_further_pages(self):
        self.pages(250, match_at=230)
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")
        self.assertEqual(self.offsets(), ["0", "100", "200"])
        self.assertNotIn("truncated", self.output.getvalue())

    def test_everything_read_and_nothing_matched_is_clear(self):
        self.pages(150)
        self.assertEqual(mb_seed.check(album()), "clear")

    def test_too_many_results_is_unknown(self):
        self.pages(10000)
        self.assertEqual(mb_seed.check(album()), "unknown")
        self.assertEqual(len(self.offsets()), mb_seed.MAX_PAGES)
        self.assertIn("truncated", self.output.getvalue())

    def test_truncated_matches_are_said_to_be_truncated(self):
        self.pages(10000, match_at=3)
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")
        self.assertIn("truncated", self.output.getvalue())

    def test_count_missing_is_unknown(self):
        self.answers["release"] = {"releases": []}
        self.assertEqual(mb_seed.check(album()), "unknown")

    def test_later_page_failing_is_unknown(self):
        self.pages(250)
        first = self.reply
        self.reply = lambda url: (http_error(503) if "offset=100" in url
                                  else first(url))
        self.assertEqual(mb_seed.check(album()), "unknown")


class ExpiryTest(unittest.TestCase):
    def test_clear_expires_after_a_day(self):
        mb_seed.require_clear_check(checked(ALBUM, hours=23))
        for age in ({"hours": 25}, {"days": 400}, {"hours": -2}):
            with self.subTest(age=age), \
                    self.assertRaisesRegex(ValueError, "check"):
                mb_seed.require_clear_check(checked(ALBUM, **age))

    def test_missing_or_bad_time_refused(self):
        for when in (None, "", "yesterday", 5, "2026-12-31T00:00:00"):
            stored = checked(ALBUM)
            stored["check"]["time"] = when
            with self.subTest(when=when), \
                    self.assertRaisesRegex(ValueError, "check"):
                mb_seed.require_clear_check(stored)


class StatusTest(Net):
    def setUp(self):
        super().setUp()
        self.mb = {"id": RELEASE, "release-group": {"id": RG}}
        self.lidarr = [{"foreignAlbumId": RG}]
        config = f"<Config><ApiKey>{KEY}</ApiKey></Config>"
        self.docker = mock.patch.object(
            mb_seed.subprocess, "run",
            return_value=subprocess.CompletedProcess([], 0, config, ""))
        self.run_mock = self.docker.start()
        self.addCleanup(self.docker.stop)

    def reply(self, url):
        return self.mb if "musicbrainz.org" in url else self.lidarr

    def status(self):
        mb_seed.main(["status", RELEASE])
        text = self.output.getvalue()
        self.assertNotIn(KEY, text)
        self.output.seek(0)
        self.output.truncate()
        return dict(line.split(": ", 1) for line in text.splitlines())

    def assertStatus(self, musicbrainz, lidarr):
        lines = self.status()
        self.assertEqual(lines["MusicBrainz"].split()[0], musicbrainz)
        self.assertEqual(lines["Lidarr"].split()[0], lidarr)

    def test_in_both(self):
        self.assertStatus("yes", "yes")
        mb, lidarr = self.requests
        self.assertIn(f"/ws/2/release/{RELEASE}?", mb.full_url)
        self.assertIn("inc=release-groups", mb.full_url)
        url = urllib.parse.unquote(lidarr.full_url)
        self.assertEqual(url, "http://127.0.0.1:8686/api/v1/album/lookup"
                              f"?term=lidarr:{RG}")
        self.assertEqual(lidarr.get_header("X-api-key"), KEY)
        self.assertEqual(lidarr.get_method(), "GET")
        self.assertEqual(self.run_mock.call_args.args[0][:3],
                         ["docker", "exec", "lidarr"])

    def test_lidarr_does_not_return_it(self):
        for answer in ([], [{"foreignAlbumId": RELEASE}]):
            with self.subTest(answer=answer):
                self.lidarr = answer
                self.assertStatus("yes", "no")

    def test_lidarr_unreachable_is_unknown(self):
        for answer in (urllib.error.URLError("refused"), http_error(503),
                       b"<html>", {"message": "x"}):
            with self.subTest(answer=answer):
                self.lidarr = answer
                self.assertStatus("yes", "unknown")

    def test_no_key_is_unknown(self):
        for failure in (FileNotFoundError("docker"),
                        subprocess.CalledProcessError(1, "docker"),
                        subprocess.TimeoutExpired("docker", 1)):
            with self.subTest(failure=failure):
                self.run_mock.side_effect = failure
                self.assertStatus("yes", "unknown")
        self.run_mock.side_effect = None
        self.run_mock.return_value = subprocess.CompletedProcess(
            [], 0, "<Config/>", "")
        self.assertStatus("yes", "unknown")

    def test_mb_does_not_have_it(self):
        self.mb = http_error(404, b'{"error": "Not Found"}')
        self.assertStatus("no", "unknown")
        self.assertEqual(len(self.requests), 1)

    def test_mb_busy_is_unknown(self):
        for answer in (http_error(503), {"error": "busy"}, {"id": RELEASE}):
            with self.subTest(answer=answer):
                self.mb = answer
                self.requests.clear()
                self.assertStatus("unknown", "unknown")
                self.assertEqual(len(self.requests), 3)

    def test_bad_mbid_rejected(self):
        with self.assertRaises(SystemExit):
            mb_seed.main(["status", "../artist"])
        self.assertEqual(self.requests, [])


OTHER = "33333333-3333-3333-3333-333333333333"


class DifferentArtistsTest(Net):
    def artists(self, *ids, **extra):
        self.answers["artist"] = listing(
            "artist", *[{"id": i, "name": "La Divina Pastora"} for i in ids],
            **extra)

    def test_listed_id_is_ignored(self):
        self.artists(RG)
        for listed in (RG, RG.upper()):
            with self.subTest(listed=listed):
                self.assertEqual(mb_seed.check(
                    album(different_artists=[listed])), "clear")

    def test_new_same_name_artist_still_blocks(self):
        self.artists(RG, OTHER)
        self.assertEqual(mb_seed.check(album(different_artists=[RG])),
                         "possible-duplicate")
        self.assertIn(f"/artist/{OTHER}", self.output.getvalue())
        self.assertNotIn(f"/artist/{RG}", self.output.getvalue())

    def test_release_release_group_and_barcode_matches_still_block(self):
        for entity, title, extra in (
                ("release-group", "Parang Lime", {}),
                ("release", "Parang Lime", {}),
                ("release", "Else", {"barcode": "5012345678900"})):
            with self.subTest(entity=entity, extra=extra):
                self.answers = {**EMPTY, entity: found(entity, title)}
                self.assertEqual(mb_seed.check(album(
                    different_artists=[RG], **extra)), "possible-duplicate")

    def test_failed_search_still_blocks(self):
        self.answers["artist"] = http_error(503)
        self.assertEqual(mb_seed.check(album(different_artists=[RG])),
                         "unknown")

    def test_truncated_search_still_blocks(self):
        self.artists(RG, count=900)
        self.assertEqual(mb_seed.check(album(different_artists=[RG])),
                         "unknown")

    def test_must_be_a_list_of_uuids(self):
        for value in (RG, ["nope"], [5], [None], {RG: 1}):
            for action in (mb_seed.check, mb_seed.seed_fields):
                with self.subTest(value=value, action=action.__name__), \
                        self.assertRaisesRegex(ValueError, "different_artists"):
                    action(album(different_artists=value))

    def test_not_sent_to_musicbrainz(self):
        self.assertEqual(mb_seed.seed_fields(album(different_artists=[RG])),
                         mb_seed.seed_fields(album()))


class AlbumKeysTest(Net):
    def test_date_and_label_mbid(self):
        fields = mb_seed.seed_fields(album(month=3, day="15", label_mbid=RG))
        for pair in [("events.0.date.month", "3"),
                     ("events.0.date.day", "15"), ("labels.0.mbid", RG)]:
            self.assertIn(pair, fields)
        keys = [k for k, _ in mb_seed.seed_fields(album())]
        for absent in ("events.0.date.month", "events.0.date.day",
                       "labels.0.mbid"):
            self.assertNotIn(absent, keys)

    def test_bad_values_rejected(self):
        for key, value in (("month", 13), ("month", 0), ("month", "March"),
                           ("day", 32), ("day", 1.5), ("day", True),
                           ("label_mbid", "x"), ("label_mbid", 5)):
            with self.subTest(key=key, value=value), \
                    self.assertRaisesRegex(ValueError, key):
                mb_seed.seed_fields(album(**{key: value}))

    def test_barcode_sent_as_digits(self):
        fields = mb_seed.seed_fields(album(barcode="0 12345-67890 5"))
        self.assertIn(("barcode", "012345678905"), fields)
        with self.assertRaisesRegex(ValueError, "barcode"):
            mb_seed.seed_fields(album(barcode="n/a"))

    def test_unknown_key_rejected(self):
        for action in (mb_seed.check, mb_seed.seed_fields):
            with self.subTest(action=action.__name__), \
                    self.assertRaisesRegex(ValueError, "lable"):
                action(album(lable="X"))

    def test_keys_the_tool_writes_are_accepted(self):
        mb_seed.seed_fields(checked(ALBUM))

    def test_committed_albums_have_only_known_keys(self):
        folder = Path(__file__).resolve().parent.parent / "docs/musicbrainz"
        for path in folder.glob("*.json"):
            with self.subTest(path=path.name):
                mb_seed.seed_fields(
                    json.loads(path.read_text(encoding="utf-8")))


NEW = "44444444-4444-4444-4444-444444444444"


def mb_credit(name="La Divina Pastora", mbid=NEW, join="",
              about="Trinidad parang", artist=None):
    return {"name": name, "joinphrase": join,
            "artist": {"id": mbid, "name": artist or name,
                       "disambiguation": about}}


def mb_release_of(credit=None, recording=None, **changes):
    """The MusicBrainz answer that matches album()."""
    credit = credit or [mb_credit()]
    track = {"position": 1, "number": "1", "title": "Anisiedad",
             "length": 301567, "artist-credit": credit,
             "recording": {"title": "Anisiedad", "length": 301567,
                           "artist-credit": recording or credit}}
    return {"id": RELEASE, "title": "Parang Lime", "date": "2010",
            "barcode": None,
            "artist-credit": [mb_credit("Various Artists", VA,
                                        about="add compilations here")],
            "media": [{"track-count": 1, "tracks": [track]}], **changes}


def with_track(**changes):
    release = mb_release_of()
    release["media"][0]["tracks"][0].update(changes)
    return release


def with_recording(**changes):
    release = mb_release_of()
    release["media"][0]["tracks"][0]["recording"].update(changes)
    return release


class VerifyNet(Net):
    def setUp(self):
        super().setUp()
        # "verify" removes published pages: never let a test see the real ones.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "mb"
        env = mock.patch.dict("os.environ",
                              {"MB_PUBLISH_DIR": str(self.folder),
                               "MB_QUEUE_FILE": str(Path(tmp.name) / "q.json")})
        env.start()
        self.addCleanup(env.stop)

    def reply(self, url):
        return self.mb


class VerifyTest(VerifyNet):
    def verify(self, mb, data=None):
        self.mb = mb
        self.output.seek(0)
        self.output.truncate()
        return mb_seed.verify(data or album(), RELEASE)

    def assertDiffers(self, mb, said, data=None):
        self.assertEqual(self.verify(mb, data), "differs")
        self.assertIn(said, self.output.getvalue())

    def test_matching_release_is_ok_with_one_read_only_request(self):
        self.assertEqual(self.verify(mb_release_of()), "ok")
        request, = self.requests
        self.assertEqual(request.get_method(), "GET")
        self.assertIn(f"/ws/2/release/{RELEASE}?", request.full_url)
        self.assertIn("inc=artist-credits+recordings",
                      urllib.parse.unquote(request.full_url))

    def test_release_fields(self):
        for changes, said in (
                ({"title": "Parang"}, "release title"),
                ({"date": "2011"}, "date"),
                ({"date": "2010-03-15"}, "date"),
                ({"date": ""}, "date"),
                ({"barcode": "602707860088"}, "barcode"),
                ({"id": RG}, "release id"),
                ({"artist-credit": [mb_credit("Various Artists", OTHER)]},
                 "release artist")):
            with self.subTest(changes=changes):
                self.assertDiffers(mb_release_of(**changes), said)

    def test_full_date_and_barcode_forms(self):
        data = album(month=3, day=15, barcode="012345678905")
        for barcode in ("012345678905", "0012345678905"):
            with self.subTest(barcode=barcode):
                self.assertEqual(self.verify(mb_release_of(
                    date="2010-03-15", barcode=barcode), data), "ok")
        self.assertDiffers(mb_release_of(date="2010-03", barcode="1"),
                           "barcode", data)

    def test_track_fields(self):
        for changes, said in (
                ({"title": "Ansiedad"}, "track 1 title"),
                ({"length": 303000}, "track 1 length"),
                ({"length": None}, "track 1 length"),
                ({"number": "A1"}, "track 1 number"),
                ({"position": 2}, "track 1 position")):
            with self.subTest(changes=changes):
                self.assertDiffers(with_track(**changes), said)
        self.assertEqual(self.verify(with_track(length=302000)), "ok")

    def test_wrong_recording(self):
        for changes, said in (
                ({"title": "Bolero"}, "track 1 recording title"),
                ({"length": 271962}, "track 1 recording length"),
                ({"length": None}, "track 1 recording length")):
            with self.subTest(changes=changes):
                self.assertDiffers(with_recording(**changes), said)
        for key in ("title", "length"):
            release = mb_release_of()
            del release["media"][0]["tracks"][0]["recording"][key]
            with self.subTest(missing=key):
                self.assertEqual(self.verify(release), "unknown")

    def test_country_is_compared_when_the_album_has_one(self):
        data = album(country="TT")
        self.assertEqual(self.verify(mb_release_of(country="TT"), data), "ok")
        for theirs in ("US", None):
            self.assertDiffers(mb_release_of(country=theirs), "country", data)
        self.assertEqual(self.verify(mb_release_of(), data), "unknown")
        self.assertEqual(self.verify(mb_release_of(country="US")), "ok")

    def test_track_count_order_and_extra_media(self):
        two = album()
        two["tracks"].append({**two["tracks"][0], "number": "2",
                              "title": "Bolero"})
        self.assertDiffers(mb_release_of(), "track count", two)
        release = mb_release_of()
        medium = release["media"][0]
        second = {**medium["tracks"][0], "position": 1, "number": "1",
                  "title": "Bolero"}
        medium["tracks"] = [second,
                            {**medium["tracks"][0], "position": 2,
                             "number": "2"}]
        medium["track-count"] = 2
        self.assertDiffers(release, "track 1 title", two)
        release = mb_release_of()
        release["media"] *= 2
        self.assertDiffers(release, "media")
        release = mb_release_of()
        release["media"][0]["data-tracks"] = [{}]
        self.assertDiffers(release, "data tracks")

    def test_credits_are_checked_on_the_track_and_the_recording(self):
        wrong = [
            [mb_credit(about="Folklore, Chiapas")],
            [mb_credit(about="")],
            [mb_credit(name="La Divina Pastora!")],
            [mb_credit(artist="Someone Else")],
            [mb_credit(join=" & ")],
            [mb_credit(), mb_credit("Sotero", OTHER)],
            []]
        for bad in wrong:
            with self.subTest(bad=bad):
                self.assertDiffers(with_track(**{"artist-credit": bad}),
                                   "track 1 credit")
                self.assertDiffers(with_recording(**{"artist-credit": bad}),
                                   "track 1 recording")

    def test_linked_credit_must_have_that_id(self):
        data = album(new_artists={})
        data["tracks"][0]["artist_credits"][0]["mbid"] = NEW
        self.assertEqual(self.verify(mb_release_of(), data), "ok")
        other = [mb_credit(mbid=OTHER)]  # same name and disambiguation
        self.assertDiffers(mb_release_of(recording=other),
                           "track 1 recording", data)

    def test_unlinked_credit_needs_a_disambiguation_to_match(self):
        for new in ({}, {"La Divina Pastora": {"sort_name": "x"}}):
            with self.subTest(new=new):
                self.assertDiffers(mb_release_of([mb_credit(about="")]),
                                   "cannot tell", album(new_artists=new))

    def test_known_namesake_is_flagged(self):
        self.assertDiffers(mb_release_of(), "different_artists",
                           album(different_artists=[NEW]))

    def test_one_name_must_be_one_artist(self):
        self.assertDiffers(mb_release_of(recording=[mb_credit(mbid=OTHER)]),
                           "more than one artist")

    def test_credit_as_expects_the_other_name(self):
        data = album(new_artists={
            "Sotero": {"credit_as": "Sotero Gomez"},
            "Sotero Gomez": {"sort_name": "Gomez, Sotero",
                             "disambiguation": "Trinidad parang"}})
        data["tracks"][0]["artist_credits"] = [{"name": "Sotero"}]
        self.assertEqual(self.verify(
            mb_release_of([mb_credit("Sotero Gomez")]), data), "ok")
        self.assertDiffers(mb_release_of([mb_credit("Sotero")]),
                           "track 1 credit", data)

    def test_credit_as_still_works_once_the_other_has_an_mbid(self):
        data = album(new_artists={"Sotero": {"credit_as": "Sotero Gomez"}})
        data["tracks"][0]["artist_credits"] = [{"name": "Sotero"}]
        self.assertDiffers(mb_release_of([mb_credit("Sotero Gomez")]),
                           "cannot tell", data)

    def test_track_without_credits_takes_the_release_credits(self):
        data = album(new_artists={})
        del data["tracks"][0]["artist_credits"]
        various = [mb_credit("Various Artists", VA)]
        self.assertEqual(self.verify(mb_release_of(various), data), "ok")
        self.assertDiffers(mb_release_of(), "track 1 credit", data)

    def test_busy_or_unreadable_is_unknown(self):
        no_recording = mb_release_of()
        del no_recording["media"][0]["tracks"][0]["recording"]
        no_artist = mb_release_of([{"name": "La Divina Pastora",
                                    "joinphrase": ""}])
        no_about = mb_release_of()
        del no_about["media"][0]["tracks"][0]["artist-credit"][0][
            "artist"]["disambiguation"]
        no_barcode = mb_release_of()
        del no_barcode["barcode"]
        for answer in (http_error(503), http_error(404), {"error": "busy"},
                       urllib.error.URLError("down"), b"<html>", {},
                       no_recording, no_artist, no_about, no_barcode,
                       mb_release_of(media=None),
                       with_track(length="301567"),
                       with_track(title=None)):
            with self.subTest(answer=answer):
                self.assertEqual(self.verify(answer), "unknown")

    def test_cli_exit_status_and_file_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "album.json"
            text = json.dumps(album())
            path.write_text(text, encoding="utf-8")
            self.mb = mb_release_of()
            mb_seed.main(["verify", str(path), RELEASE])
            self.assertIn("verify: ok", self.output.getvalue())
            for answer in (mb_release_of(title="x"), http_error(503)):
                self.mb = answer
                with self.assertRaises(SystemExit) as stop:
                    mb_seed.main(["verify", str(path), RELEASE])
                self.assertEqual(stop.exception.code, 1)
            self.requests.clear()
            with self.assertRaises(SystemExit):
                mb_seed.main(["verify", str(path), "../artist"])
            self.assertEqual(self.requests, [])
            self.assertEqual(path.read_text(encoding="utf-8"), text)

class VerifyRemovesPageTest(VerifyNet):
    def publish(self, data):
        return mb_seed.publish(data["title"], mb_seed.render_page(
            mb_seed.seed_fields(data), data["title"]))

    def run_verify(self, data=None, mb=None):
        self.mb = mb_release_of() if mb is None else mb
        src = self.folder.parent / "album.json"
        src.write_text(json.dumps(data or album()), encoding="utf-8")
        self.output.seek(0)
        self.output.truncate()
        try:
            mb_seed.main(["verify", str(src), RELEASE])
        except SystemExit as stop:
            return stop.code
        return 0

    def names(self):
        return sorted(path.name for path in self.folder.iterdir())

    def assertQuiet(self):
        """Nothing said about pages; only the "not queued" warning."""
        first, *rest = self.output.getvalue().splitlines()
        self.assertEqual(first, "verify: ok")
        self.assertTrue(all("not queued" in line for line in rest), rest)

    def index(self):
        return (self.folder / "index.html").read_text(encoding="utf-8")

    def test_ok_removes_only_this_page_and_rebuilds_the_index(self):
        self.publish(album())
        self.publish(album(title="Parang Lime 2"))
        self.assertEqual(self.run_verify(), 0)
        self.assertEqual(self.names(), ["index.html", "parang-lime-2.html"])
        self.assertEqual([a["href"] for a, _ in links(self.index())],
                         ["parang-lime-2.html"])
        self.assertEqual(self.output.getvalue().count("removed"), 1)

    def test_differs_and_unknown_keep_the_page(self):
        self.publish(album())
        before = self.index()
        for answer in (mb_release_of(date="2011"), http_error(503)):
            self.assertEqual(self.run_verify(mb=answer), 1)
            self.assertEqual(self.names(), ["index.html", "parang-lime.html"])
            self.assertEqual(self.index(), before)
            self.assertNotIn("page", self.output.getvalue())

    def test_nothing_published_says_and_creates_nothing(self):
        self.assertEqual(self.run_verify(), 0)
        self.assertQuiet()
        self.assertFalse(self.folder.exists())
        self.publish(album(title="Other"))
        before = self.index()
        self.assertEqual(self.run_verify(), 0)
        self.assertQuiet()
        self.assertEqual(self.names(), ["index.html", "other.html"])
        self.assertEqual(self.index(), before)

    def test_another_album_with_the_same_file_name_is_kept(self):
        longer = album()
        longer["tracks"] = longer["tracks"] * 2
        for other in (album(title="Parang, Lime!"),
                      album(artist_credits=[{"name": "Sotero"}]), longer):
            with self.subTest(other=other):
                path = self.publish(other)
                self.assertEqual(path.name, "parang-lime.html")
                before = path.read_bytes()
                self.assertEqual(self.run_verify(), 0)
                self.assertEqual(path.read_bytes(), before)
                self.assertIn("kept", self.output.getvalue())

    def test_a_title_named_index_never_removes_the_index(self):
        self.publish(album(title="Index"))
        self.assertEqual(self.run_verify(
            album(title="Index"), mb_release_of(title="Index")), 0)
        self.assertEqual(self.names(), ["index.html"])

    def test_page_corrected_after_publishing_is_still_removed(self):
        older = album(year="2009")
        older["tracks"][0]["title"] = "Ansiedad"
        self.publish(older)
        self.assertEqual(self.run_verify(), 0)
        self.assertEqual(self.names(), ["index.html"])

    def test_failure_to_remove_only_warns(self):
        self.publish(album())
        with mock.patch.object(Path, "unlink", side_effect=OSError("denied")):
            self.assertEqual(self.run_verify(), 0)
        self.assertIn("warning", self.output.getvalue())
        self.assertNotIn("removed", self.output.getvalue())
        self.assertIn("parang-lime.html", self.names())

    def test_failure_to_rebuild_the_index_only_warns(self):
        self.publish(album())
        with mock.patch("os.replace", side_effect=OSError("full")):
            self.assertEqual(self.run_verify(), 0)
        self.assertIn("removed", self.output.getvalue())
        self.assertIn("warning", self.output.getvalue())
        self.assertEqual(self.names(), ["index.html"])


if __name__ == "__main__":
    unittest.main()
