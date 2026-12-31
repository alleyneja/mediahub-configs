"""Tests for mb_seed.py. ffprobe is stubbed; no audio files or network needed."""
import contextlib
import copy
import io
import json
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
    "tracks": [{"number": "1", "title": "Anisiedad", "length_ms": 301567,
                "artist_credits": [{"name": "La Divina Pastora"}]}],
}


def album(**changes):
    return {**copy.deepcopy(ALBUM), **changes}


def checked(data, result="clear"):
    return {**data, "check": {"result": result,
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


class CliTest(unittest.TestCase):
    def test_page_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "album.json", Path(tmp) / "page.html"
            src.write_text(json.dumps(checked(ALBUM)), encoding="utf-8")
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


EMPTY = {"artist": {"artists": []}, "release-group": {"release-groups": []},
         "release": {"releases": []}}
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
        replies = [http_error(503), {"releases": [{"title": "A"}]}]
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
    return {entity + "s": [{"id": RG, "title": title, **extra}]}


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

    def test_searches_the_main_title_and_escapes_quotes(self):
        mb_seed.check(album(title='A "B": Subtitle'))
        self.assertEqual(self.searched("release-group"),
                         ['releasegroup:"A \\"B\\""'])

    def test_various_artists_is_not_searched(self):
        for credit in ({"name": "Various Artists", "mbid": VA},
                       {"name": "various artists"}):
            with self.subTest(credit=credit):
                self.requests.clear()
                mb_seed.check(album(artist_credits=[credit], tracks=[
                    {"title": "T"}]))
                self.assertEqual(self.searched("artist"), [])

    def test_existing_artist_without_mbid(self):
        self.answers["artist"] = {"artists": [
            {"id": RG, "name": "Other", "aliases": [
                {"name": "la divina pastora"}]}]}
        self.assertEqual(mb_seed.check(album()), "possible-duplicate")
        self.assertIn(f"/artist/{RG}", self.output.getvalue())
        # Linking the artist by mbid settles it.
        linked = album()
        linked["tracks"][0]["artist_credits"][0]["mbid"] = RG
        self.assertEqual(mb_seed.check(linked), "clear")

    def test_partial_artist_name_does_not_match(self):
        self.answers["artist"] = {"artists": [{"id": RG, "name": "Pastora"}]}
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
        self.assertEqual(stored.pop("check")["result"], "clear")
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
                mb_seed.main(["check", str(self.src)])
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


if __name__ == "__main__":
    unittest.main()
