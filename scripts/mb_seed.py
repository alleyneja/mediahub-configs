#!/usr/bin/env python3
"""Prepare a pre-filled MusicBrainz "Add release" form. It never submits anything.

  mb_seed.py draft FOLDER -o album.json   read tags and durations from the files
  (research the album, add "sources", settle and empty "needs_review")
  mb_seed.py check album.json             look for duplicates on MusicBrainz
  mb_seed.py page album.json -o page.html a person opens this, checks and submits
  mb_seed.py page album.json --publish    the same, served at https://mb.lan/
  mb_seed.py verify album.json MBID       does the entered release match the file?
                                          if so, remove its published page
  mb_seed.py status RELEASE_MBID          does MusicBrainz / Lidarr have it yet?
  mb_seed.py queue album.json MBID        queue an album verified earlier for
                                          mb_lidarr_import.py ("verify" does it)

"check" exits non-zero unless it is clear. "page" refuses unless "check" was
clear in the last 24 hours and album.json is unchanged since, or --force is
given after a person has looked at the matches.

The data becomes public, so unknown fields are omitted, never guessed.
Field names: https://musicbrainz.org/doc/Development/Seeding/Release_Editor
and .../Seeding/Artist_Editor; name, sort_name, comment and edit_note are the
fields of the server's lib/MusicBrainz/Server/Form/Artist.pm and EditNote.pm.
"""
import argparse
import datetime
import fcntl
import hashlib
import html
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

MB_API = "https://musicbrainz.org/ws/2/"
USER_AGENT = ("mediahub-mb-seed/0.1 "
              "(https://github.com/alleyneja/mediahub-configs)")
MUSIC_ROOT = "/mnt/media/music"
QUEUE_FILE = "~/.local/state/mb-lidarr-queue.json"  # MB_QUEUE_FILE overrides
PUBLISH_DIR = "/srv/docker/caddy/config/mb"  # MB_PUBLISH_DIR overrides
PUBLISH_URL = "https://mb.lan/"
PAGE_TITLE = "Add to MusicBrainz: "
MB_INTERVAL = 1.0  # MusicBrainz allows one request a second
TRIES = 3
LENGTH_SLACK_MS = 1000  # a length retyped as m:ss loses the fraction
PAGE_SIZE = 100
MAX_PAGES = 5  # per search; more results than this count as not looked at
CHECK_MAX_AGE = datetime.timedelta(hours=24)
LIDARR_CONTAINER = "lidarr"
LIDARR_API = "http://127.0.0.1:8686/api/v1/"
FETCH_ERRORS = (OSError, ValueError, http.client.HTTPException)
RELEASE_ADD_URL = "https://musicbrainz.org/release/add"
ARTIST_ADD_URL = "https://musicbrainz.org/artist/create"
ARTIST_TYPE_IDS = {"person": "1", "group": "2"}
# Ids of MusicBrainz's gender table; 4 is "Not applicable".
ARTIST_GENDER_IDS = {"male": "1", "female": "2", "other": "3",
                     "non-binary": "5"}
NEW_ARTIST_KEYS = {"sort_name", "disambiguation", "type", "credit_as", "area",
                   "gender", "begin_year"}
VARIOUS = "Various Artists"
VARIOUS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
# "Vol 2", "Vol.2", "Volume III". Not "Vol 1-3", "Vol 1 & 2" or "Vol 1.5".
VOLUME = re.compile(
    r"\bvol(?:ume)?(?:\.\s*|\s+|(?=\d))(\d+|[ivxl]+)(?![\w'\u2019])"
    r"(?!\s*(?:[-\u2013\u2014&+/,.]|and\b|to\b)\s*(?:\d|[ivxl]+\b))",
    re.IGNORECASE)
ROMAN = re.compile(r"(?:xl|l?x{0,3})(?:ix|iv|v?i{0,3})")
AUDIO_SUFFIXES = {".aac", ".aiff", ".alac", ".flac", ".m4a", ".mp3", ".ogg",
                  ".opus", ".wav", ".wma"}
# Every top-level key of album.json: a mistyped one must not be silently dropped.
ALBUM_KEYS = {"title", "types", "status", "artist_credits", "year", "month",
              "day", "country", "label", "label_mbid", "barcode", "format",
              "different_artists", "sources", "needs_review", "tracks",
              "new_artists", "folder",  # "folder": under MUSIC_ROOT
              "check"}  # "check" is written by "check"
# Signs that one tag may name several artists. A person decides; never split here.
COMBINED_ARTIST = re.compile(
    r"[,;&]| / |\b(?:feat|ft|featuring)\b| (?:and|y|x|\+|vs\.?|with) ", re.I)


def probe(path):
    """Return (tags with lower-case keys, length in ms or None)."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json", "-show_entries",
         "format=duration:format_tags:stream=codec_type:stream_tags",
         str(path)],
        capture_output=True, encoding="utf-8", check=True)
    data = json.loads(result.stdout)
    tags = {}
    # Ogg and Opus keep their tags on the stream, most others on the container.
    # Other streams (cover art) have their own titles, so only audio counts.
    audio = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    for source in [*audio, data.get("format", {})]:
        for key, value in source.get("tags", {}).items():
            if value.strip():
                tags[key.lower()] = value.strip()
    duration = data.get("format", {}).get("duration")
    return tags, round(float(duration) * 1000) if duration else None


def leading_int(value):
    match = re.match(r"\s*(\d+)", value or "")
    return int(match.group(1)) if match else None


def is_multi_disc(tags):
    """True if a disc number or disc total in the tags is above one."""
    disc = tags.get("disc", "")
    total = re.search(r"/\s*(\d+)", disc)
    values = (disc, total.group(1) if total else None,
              tags.get("disctotal"), tags.get("totaldiscs"))
    return any((leading_int(value) or 0) > 1 for value in values)


def year_of(tags):
    match = re.match(r"\d{4}", tags.get("date") or tags.get("year") or "")
    return match.group(0) if match else None


def shared(values, what, review):
    """The one value all files agree on, else None and a note for the person."""
    found = set(values)
    if len(found) == 1 and None not in found:
        return found.pop()
    seen = ", ".join(sorted(repr(v) for v in found if v is not None))
    review.append(f"{what} is missing or differs between files "
                  f"({seen or 'none found'}): fill it in from a source")
    return None


def flag_combined(name, where, review):
    if COMBINED_ARTIST.search(name):
        review.append(f"{where}: {name!r} may be more than one artist; "
                      "split the credit or confirm it is one name")


def draft(folder):
    """Build an album dict from the audio files in folder. "sources" is empty."""
    folder = Path(folder).resolve()
    paths = sorted(p for p in folder.iterdir()
                   if p.suffix.lower() in AUDIO_SUFFIXES)
    if not paths:
        raise ValueError(f"no audio files in {folder}")
    files = [(path, *probe(path)) for path in paths]
    if any(is_multi_disc(tags) for _, tags, _ in files):
        raise ValueError("more than one disc: multi-disc albums are not supported")
    files.sort(key=lambda f: (leading_int(f[1].get("track")) is None,
                              leading_int(f[1].get("track")) or 0, f[0].name))

    review, tracks = [], []
    for path, tags, length in files:
        number = leading_int(tags.get("track"))
        track = {}
        if number is None:
            review.append(f"{path.name}: no track number; check the order")
        else:
            track["number"] = str(number)
        if "title" in tags:
            track["title"] = tags["title"]
        else:
            review.append(f"{path.name}: no title tag")
        if length:
            track["length_ms"] = length
        else:
            review.append(f"{path.name}: no duration")
        if "artist" in tags:
            track["artist_credits"] = [{"name": tags["artist"]}]
            flag_combined(tags["artist"], path.name, review)
        else:
            review.append(f"{path.name}: no artist tag")
        tracks.append(track)

    numbers = [leading_int(tags.get("track")) for _, tags, _ in files]
    totals = [int(m.group(1)) for _, tags, _ in files
              if (m := re.search(r"/\s*(\d+)", tags.get("track", "")))]
    if None not in numbers and (
            numbers != list(range(1, len(files) + 1))
            or any(total != len(files) for total in totals)):
        review.append("track numbers do not match the files (missing or repeated "
                      "tracks?): check the full track list")

    album = {}
    root = Path(MUSIC_ROOT).resolve()
    if root in folder.parents:
        album["folder"] = folder.relative_to(root).as_posix()
    title = shared((t.get("album") for _, t, _ in files), "album tag", review)
    if title:
        album["title"] = title

    album_artists = {t.get("album_artist") or t.get("albumartist")
                     for _, t, _ in files}
    if folder.parent.name == VARIOUS:
        artist = VARIOUS
        album["types"] = ["album", "compilation"]
        others = sorted(album_artists - {VARIOUS, None})
        if others:
            review.append(f"folder says {VARIOUS} but the album artist tag says "
                          f"{', '.join(others)}: confirm the release artist")
    else:
        if album_artists == {None}:
            album_artists = {t.get("artist") for _, t, _ in files}
        artist = shared(album_artists, "release artist", review)
    if artist:
        credit = {"name": artist}
        if artist == VARIOUS:
            credit["mbid"] = VARIOUS_MBID
        else:
            flag_combined(artist, "release artist", review)
        album["artist_credits"] = [credit]

    year = shared((year_of(t) for _, t, _ in files), "date tag", review)
    if year:
        album["year"] = year
        review.append(f"year {year} comes from the file tags, which may give an "
                      "upload or reissue date: confirm it against a source")

    return {**album, "sources": [], "needs_review": review, "tracks": tracks}


def credit_fields(prefix, credits, where):
    if not isinstance(credits, list) or not all(
            isinstance(c, dict) and all(
                isinstance(c.get(key) or "", str)
                for key in ("mbid", "name", "join"))
            for c in credits):
        raise ValueError(f"{where}: artist_credits must be a list of objects "
                         "with text values")
    if not all((c.get("name") or "").strip() or (c.get("mbid") or "").strip()
               for c in credits):
        raise ValueError(f"{where}: every entry in artist_credits needs a "
                         "name or an mbid")
    # Without a join phrase MusicBrainz runs the names together ("AB").
    if not all((c.get("join") or "").strip() for c in credits[:-1]):
        raise ValueError(f'{where}: every artist credit but the last needs a '
                         '"join" such as " & "')
    fields = []
    for index, credit in enumerate(credits):
        base = f"{prefix}artist_credit.names.{index}."
        for key, value in (("mbid", credit.get("mbid")),
                           ("name", credit.get("name")),
                           ("artist.name", credit.get("name")),
                           ("join_phrase", credit.get("join"))):
            if value and (key == "join_phrase" or value.strip()):
                fields.append((base + key, value))
    return fields


def as_uuid(value, key):
    try:
        if not isinstance(value, str):
            raise ValueError
        return str(uuid.UUID(value))
    except ValueError:
        raise ValueError(f"{key}: {value!r} is not an MBID") from None


def different_artists(album):
    """Artist ids a person has confirmed are other acts with a name of ours."""
    ids = album.get("different_artists", [])
    if not isinstance(ids, list):
        raise ValueError("different_artists must be a list of artist MBIDs")
    return {as_uuid(i, "different_artists") for i in ids}


def check_keys(album):
    unknown = sorted(set(album) - ALBUM_KEYS)
    if unknown:
        raise ValueError("unknown album keys: " + ", ".join(unknown))


def date_part(album, key, highest):
    """album[key] as a number from 1 to highest, or None if absent."""
    value = album.get(key)
    if value is None or value == "":
        return None
    if (type(value) not in (int, str) or not str(value).isdecimal()
            or not 1 <= int(value) <= highest):
        raise ValueError(f"{key} must be a number from 1 to {highest}")
    return int(value)


def barcode_digits(barcode):
    digits = re.sub(r"\D", "", str(barcode))
    if not digits:
        raise ValueError("barcode has no digits")
    return digits


def edit_note(sources):
    return ("Prepared by Claude (AI). The submitter reviewed it before "
            "submitting.\n\nSources:\n" + "\n".join(sources))


def seed_fields(album):
    """Form fields for an album. Raises ValueError if it is not ready."""
    check_keys(album)
    different_artists(album)  # validated only; MusicBrainz is not sent these
    if album.get("needs_review"):
        raise ValueError("needs_review is not empty:\n- "
                         + "\n- ".join(album["needs_review"]))
    sources = album.get("sources")
    if not isinstance(sources, list) or not sources or not all(
            isinstance(s, str) and s.startswith(("http://", "https://"))
            for s in sources):
        raise ValueError("sources must be a non-empty list of URLs")
    if not album.get("title") or not album.get("tracks"):
        raise ValueError("title and tracks are required")
    for position, track in enumerate(album["tracks"], 1):
        title = track.get("title") if isinstance(track, dict) else None
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"track {position} needs a title")
    types = album.get("types") or []
    if not isinstance(types, list) or not all(isinstance(t, str) for t in types):
        raise ValueError('types must be a list, such as ["album"]')

    fields = []

    def add(key, value):
        if value:
            fields.append((key, str(value)))

    add("name", album["title"])
    for release_type in types:
        add("type", release_type)
    add("status", album.get("status"))
    if album.get("barcode"):
        add("barcode", barcode_digits(album["barcode"]))
    add("events.0.date.year", album.get("year"))
    add("events.0.date.month", date_part(album, "month", 12))
    add("events.0.date.day", date_part(album, "day", 31))
    add("events.0.country", album.get("country"))
    add("labels.0.name", album.get("label"))
    if album.get("label_mbid"):
        add("labels.0.mbid", as_uuid(album["label_mbid"], "label_mbid"))
    fields += credit_fields("", album.get("artist_credits") or [], "release")
    add("mediums.0.format", album.get("format"))
    for index, track in enumerate(album["tracks"]):
        prefix = f"mediums.0.track.{index}."
        add(prefix + "name", track.get("title"))
        add(prefix + "number", track.get("number"))
        add(prefix + "length", track.get("length_ms"))
        fields += credit_fields(prefix, track.get("artist_credits") or [],
                                f"track {index + 1}")
    add("edit_note", edit_note(sources))
    return fields


def artist_note(album):
    lines = [f"New artist credited on the album {album['title']!r}."]
    if album.get("barcode"):
        lines.append(f"Barcode: {barcode_digits(album['barcode'])}")
    lines.append("Prepared by Claude (AI). The submitter reviewed it before "
                 "submitting.")
    return "\n".join(lines) + "\n\nSources:\n" + "\n".join(album["sources"])


def new_artist_entries(album):
    """album["new_artists"], checked, keyed for comparing names."""
    given = album.get("new_artists") or {}
    if not isinstance(given, dict) or not all(
            isinstance(entry, dict)
            and all(isinstance(value, str) for key, value in entry.items()
                    if key != "begin_year")
            for entry in given.values()):
        raise ValueError("new_artists must map credit names to objects with "
                         "text values (begin_year is a number)")
    for name, entry in given.items():
        unknown = sorted(set(entry) - NEW_ARTIST_KEYS)
        if unknown:
            raise ValueError(f"new_artists {name!r}: unknown keys "
                             + ", ".join(unknown))
    return {artist_key(name): entry for name, entry in given.items()}


def new_artist_links(album):
    """([(name, "Add artist" URL)], [notes]) for the credits without an mbid.

    An entry with "credit_as" gets no link of its own: it is credited under
    that other name until the owner decides whether they are the same act.
    """
    entries = new_artist_entries(album)
    unlinked = unlinked_artists(album)
    links, notes, linked, same_as = [], [], set(), []
    for key, name in unlinked.items():
        entry = entries.get(key, {})
        other = entry.get("credit_as", "").strip()
        if other:
            same_as.append((name, other))
            continue
        sort_name = entry.get("sort_name", "").strip()
        if not sort_name:
            raise ValueError(f"new_artists {name!r}: needs a sort_name")
        query = {"edit-artist.name": name, "edit-artist.sort_name": sort_name}
        if entry.get("disambiguation"):
            query["edit-artist.comment"] = entry["disambiguation"]
        if entry.get("type"):
            if entry["type"] not in ARTIST_TYPE_IDS:
                raise ValueError(f"new_artists {name!r}: type must be one of "
                                 + ", ".join(ARTIST_TYPE_IDS))
            query["edit-artist.type_id"] = ARTIST_TYPE_IDS[entry["type"]]
        if entry.get("area"):
            query["edit-artist.area.name"] = entry["area"]
        if entry.get("gender"):
            if entry["gender"] not in ARTIST_GENDER_IDS:
                raise ValueError(f"new_artists {name!r}: gender must be one of "
                                 + ", ".join(ARTIST_GENDER_IDS))
            if entry.get("type") != "person":
                raise ValueError(f"new_artists {name!r}: gender needs type "
                                 '"person"')
            query["edit-artist.gender_id"] = ARTIST_GENDER_IDS[entry["gender"]]
        if "begin_year" in entry:
            year = entry["begin_year"]
            if type(year) is not int or not 1 <= year <= 9999:
                raise ValueError(f"new_artists {name!r}: begin_year must be a "
                                 "year as a number")
            query["edit-artist.period.begin_date.year"] = str(year)
        query["edit-artist.edit_note"] = artist_note(album)
        links.append((name,
                      f"{ARTIST_ADD_URL}?{urllib.parse.urlencode(query)}"))
        linked.add(key)
    for name, other in same_as:
        if artist_key(other) not in linked:
            raise ValueError(f"new_artists {name!r}: credit_as {other!r} is "
                             "not a credit that gets its own link")
        notes.append(f'"{name}" has no link of its own: it is probably, but '
                     f'not provenly, the same person as "{other}". Decide '
                     "that before using the release form.")
    return links, notes


def artist_section(links, notes):
    if not links:
        return ""
    items = "\n".join(
        f'<li><a href="{html.escape(url)}" target="_blank" '
        f'rel="noopener">Add artist: {html.escape(name)}</a></li>'
        for name, url in links)
    remarks = "".join(f"<p><strong>Note:</strong> {html.escape(note)}</p>\n"
                      for note in notes)
    area_hint = ""
    if any("edit-artist.area.name=" in url for _, url in links):
        area_hint = ("<p>The Area is only typed into its search box: pick the "
                     "Area from the dropdown list.</p>\n")
    return f"""<h2>Create these artists first</h2>
<p>Each link opens MusicBrainz's "Add artist" form, filled in, in a new tab.
Log in there first. Check that the artist is not already listed, then click
"Enter edit" yourself.</p>
<ul>
{items}
</ul>
{area_hint}{remarks}<p>Then send back the link to each new artist, and use a rebuilt page
for the release. Do not use the button below before that.</p>
<h2>Then the release</h2>
"""


def render_page(fields, title, links=(), notes=()):
    """A local HTML page whose button POSTs the fields to MusicBrainz.

    Above it, a link for each artist to create first.
    """
    inputs = "\n".join(
        f'<input type="hidden" name="{html.escape(name)}" '
        f'value="{html.escape(value)}">'
        for name, value in fields)
    heading = html.escape(title)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{PAGE_TITLE}{heading}</title>
</head>
<body>
<h1>{heading}</h1>
{artist_section(links, notes)}<p>This opens MusicBrainz's "Add release" form, already filled in. Nothing is
saved until you check every field there and click "Enter edit" yourself.</p>
<form action="{RELEASE_ADD_URL}" method="post" enctype="multipart/form-data" accept-charset="utf-8">
{inputs}
<button type="submit">Open in MusicBrainz</button>
</form>
</body>
</html>
"""


def slug(title):
    """A file name for the title: a-z, 0-9 and hyphens, never "index"."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore")
    name = re.sub(r"[^a-z0-9]+", "-", plain.decode().lower())[:80].strip("-")
    if not name:  # no Latin letters at all
        return "album-" + hashlib.sha256(title.encode()).hexdigest()[:8]
    return "index-album" if name == "index" else name


def write_public(path, text):
    """Replace the file in one step, readable by the web server's user."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".",
                                         suffix=".tmp")
    try:
        with open(handle, "w", encoding="utf-8") as output:
            output.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def render_index(folder):
    """Links to every published page in the folder, by album title."""
    pages = []
    for path in folder.glob("*.html"):
        if path.name == "index.html":
            continue
        found = re.search(f"<title>{PAGE_TITLE}(.*?)</title>",
                          path.read_text(encoding="utf-8"), re.S)
        title = html.unescape(found[1]) if found else path.stem
        pages.append((title.casefold(), title, path.name))
    items = "\n".join(
        f'<li><a href="{urllib.parse.quote(name)}">{html.escape(title)}</a></li>'
        for _, title, name in sorted(pages))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Albums to add to MusicBrainz</title>
</head>
<body>
<h1>Albums to add to MusicBrainz</h1>
<ul>
{items}
</ul>
</body>
</html>
"""


def publish_folder():
    return Path(os.environ.get("MB_PUBLISH_DIR") or PUBLISH_DIR)


def page_path(folder, title):
    return folder / f"{slug(title)}.html"


def write_index(folder):
    write_public(folder / "index.html", render_index(folder))


def publish(title, text):
    """Write the page and a new index to the served folder. Returns the path."""
    folder = publish_folder()
    folder.mkdir(parents=True, exist_ok=True)
    if folder.stat().st_mode & 0o755 != 0o755:
        folder.chmod(0o755)
    path = page_path(folder, title)
    write_public(path, text)
    write_index(folder)
    return path


def release_identity(fields):
    """What tells one album's form from another's with the same file name.

    Title, release artists and track count: corrections made after publishing,
    such as to a date or a track title, do not change these.
    """
    return ([value for name, value in fields if name == "name"],
            [value for name, value in fields
             if re.fullmatch(r"artist_credit\.names\.\d+\.name", name)],
            sum(bool(re.fullmatch(r"mediums\.0\.track\.\d+\.name", name))
                for name, _ in fields))


def unpublish(album):
    """Remove the album's published page, so it cannot be submitted again.

    Problems are only printed: the entry on MusicBrainz is already verified.
    """
    folder = publish_folder()
    path = page_path(folder, album["title"])
    try:
        if not path.is_file():
            return
        inputs = re.findall(
            r'<input type="hidden" name="([^"]*)" value="([^"]*)">',
            path.read_text(encoding="utf-8"))
        theirs = [(html.unescape(n), html.unescape(v)) for n, v in inputs]
        if release_identity(theirs) != release_identity(seed_fields(album)):
            print(f"kept {path}: its title, artists or track count differ "
                  "from this album")
            return
        path.unlink()
        print(f"removed the published page {path}")
        write_index(folder)
    except (OSError, ValueError) as error:
        print(f"warning: could not tidy the published pages: {error}")


_last_request = time.monotonic()


def mb_get(path, params):
    """One MusicBrainz request, spaced from the last. Raises FETCH_ERRORS."""
    global _last_request
    wait = _last_request + MB_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    url = MB_API + path + "?" + urllib.parse.urlencode({**params, "fmt": "json"})
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    finally:
        _last_request = time.monotonic()
    if not isinstance(data, dict) or "error" in data:
        raise ValueError("MusicBrainz returned an error")
    return data


def back_off(attempt):
    """Wait longer before each retry: a busy server needs the room."""
    if attempt:
        time.sleep(2 ** attempt)


class Results(list):
    """Search results. truncated: MusicBrainz has more than were read."""

    truncated = False


def mb_page(entity, query, offset):
    """(results, total count), or None if busy or failed every try."""
    params = {"query": query, "limit": PAGE_SIZE}
    if offset:
        params["offset"] = offset
    for attempt in range(TRIES):
        back_off(attempt)
        try:
            data = mb_get(entity, params)
            found, count = data[entity + "s"], data["count"]
            if isinstance(found, list) and isinstance(count, int):
                return found, count
        except (*FETCH_ERRORS, KeyError):
            pass
    return None


def mb_search(entity, query, pages=MAX_PAGES):
    """Up to "pages" pages of results, or None if unknown."""
    results, count = Results(), 0
    for _ in range(pages):
        page = mb_page(entity, query, len(results))
        if page is None:
            if not count:
                return None
            break
        found, count = page
        results.extend(found)
        if not found or len(results) >= count:
            break
    results.truncated = len(results) < count
    return results


def normalise(text):
    """Lower case, no accents or punctuation, for comparing names."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("&", " and "))
    text = "".join(c for c in text
                   if not unicodedata.combining(c) and c not in "'\u2019")
    words = "".join(c if c.isalnum() else " " for c in text).split()
    return " ".join(words) or text.strip()


def main_title(title):
    """The title without a subtitle or a trailing remark in brackets."""
    return re.split(r":| [-\u2013\u2014] | [(\[]", title)[0].strip() or title


def volume_number(title):
    """The volume the title states, or None if none can be read for sure."""
    numbers = set()
    for found in VOLUME.finditer(title):
        text = found[1].lower()
        if text.isdecimal():
            numbers.add(int(text))
        elif ROMAN.fullmatch(text):
            values = [{"i": 1, "v": 5, "x": 10, "l": 50}[c] for c in text]
            numbers.add(sum(-v if v < after else v for v, after
                            in zip(values, values[1:] + [0])))
        else:
            return None
    return numbers.pop() if len(numbers) == 1 else None


def same_title(ours, theirs):
    volumes = volume_number(ours), volume_number(theirs)
    if None not in volumes and volumes[0] != volumes[1]:
        return False  # two releases in one series

    def forms(title):
        return {normalise(title), normalise(main_title(title))}
    return bool(forms(ours) & forms(theirs))


def phrase(text):
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def artist_key(name):
    """For comparing artists: "The Band" and "Band" are the same."""
    return normalise(name).removeprefix("the ")


def is_various(credit):
    return (credit.get("mbid") == VARIOUS_MBID
            or normalise(credit.get("name") or "") == normalise(VARIOUS))


def unlinked_artists(album):
    """Names credited without an mbid, each once. Validates the credits."""
    groups = [("release", album.get("artist_credits") or [])]
    for position, track in enumerate(album.get("tracks") or [], 1):
        if not isinstance(track, dict):
            raise ValueError(f"track {position} is not an object")
        groups.append((f"track {position}",
                       track.get("artist_credits") or []))
    names = {}
    for where, credits in groups:
        credit_fields("", credits, where)
        for credit in credits:
            name = (credit.get("name") or "").strip()
            if (name and not (credit.get("mbid") or "").strip()
                    and not is_various(credit)):
                names.setdefault(artist_key(name), name)
    return names


def artist_scope(credits):
    """A query clause for the release artists, or None (e.g. Various)."""
    clauses = []
    for credit in credits:
        if is_various(credit):
            continue
        mbid = (credit.get("mbid") or "").strip()
        clauses.append(f"arid:{uuid.UUID(mbid)}" if mbid else
                       f"artist:{phrase(credit['name'].strip())}")
    return f"({' OR '.join(clauses)})" if clauses else None


def loose_terms(title):
    """The title's words for an unquoted search, so apostrophes matter less."""
    words = re.findall(r"[^\W_]+", main_title(title).lower())
    return " ".join([w for w in words if len(w) > 1] or words)


def barcode_query(barcode):
    digits = barcode_digits(barcode)
    # A 12-digit UPC is also stored as a 13-digit EAN with a leading zero.
    forms = [digits]
    if len(digits) == 12:
        forms.append("0" + digits)
    elif len(digits) == 13 and digits.startswith("0"):
        forms.append(digits[1:])
    return " OR ".join(f"barcode:{form}" for form in forms)


def readable(item, key):
    """The text at item[key]. ValueError if the result is not as expected."""
    if not isinstance(item, dict) or not isinstance(item.get(key), str):
        raise ValueError("unreadable search result")
    return item[key]


def describe(entity, item):
    """One line about an existing release or release group."""
    credits = item.get("artist-credit")
    by = "".join(str(c.get("name") or "") + str(c.get("joinphrase") or "")
                 for c in (credits if isinstance(credits, list) else [])
                 if isinstance(c, dict))
    return (f"existing {entity}: {item.get('title')!r} by {by or '?'} "
            f"https://musicbrainz.org/{entity}/{item.get('id')}")


def describe_artist(name, item, ignored=frozenset()):
    """A line if this search result is the named artist, else None.

    ignored: ids of other acts with the same name.
    """
    aliases = item.get("aliases") if isinstance(item, dict) else None
    names = [readable(item, "name"),
             *(readable(alias, "name") for alias in aliases or [])]
    if (artist_key(name) not in map(artist_key, names)
            or item.get("id") in ignored):
        return None
    about = item.get("disambiguation")
    return (f"existing artist for {name!r}: {item['name']}"
            f"{f' ({about})' if about else ''} "
            f"https://musicbrainz.org/artist/{item.get('id')} "
            "(if it is the same one, add its mbid to the credit)")


class Findings:
    """What the searches of one check turned up. Prints as it goes."""

    def __init__(self):
        self.matches, self.unknown = set(), False

    def search(self, entity, query, what, match, pages=MAX_PAGES,
               read_all=True):
        """match(item) gives a line for a match, else None.

        read_all=False is for an extra, looser search whose tail can be left.
        """
        found = mb_search(entity, query, pages)
        if found is None:
            self.unknown = True
            print(f"could not search {what}")
            return
        hits, unreadable = 0, False
        for item in found:
            try:
                line = match(item)
            except (ValueError, TypeError):
                unreadable = True
                continue
            if line:
                hits += 1
                if line not in self.matches:
                    self.matches.add(line)
                    print(line)
        if unreadable:
            self.unknown = True
            print(f"could not read some results for {what}")
        if found.truncated:
            read = ("page was" if pages == 1
                    else f"{len(found)} results were")
            print(f"list of {what} truncated: only the first {read} read")
            if read_all and not hits:
                self.unknown = True

    def verdict(self):
        if self.matches:
            return "possible-duplicate"
        return "unknown" if self.unknown else "clear"


def check(album):
    """Look for the album and its unlinked artists. Prints what matches.

    Returns "clear", "possible-duplicate" or "unknown".
    """
    title = album.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title is required")
    check_keys(album)
    ignored = different_artists(album)
    artists = unlinked_artists(album)
    credits = album.get("artist_credits") or []
    scope = artist_scope(credits)
    barcode = (barcode_query(album["barcode"])
               if album.get("barcode") else None)
    findings = Findings()

    def titled(entity):
        def match(item):
            if same_title(title, readable(item, "title")):
                return describe(entity, item)
            return None
        return match

    def any_release(item):
        if not isinstance(item, dict):
            raise ValueError("unreadable search result")
        return describe("release", item)

    if barcode:
        findings.search("release", barcode, "releases by barcode", any_release)
    for entity, field in (("release-group", "releasegroup"),
                          ("release", "release")):
        query = f"{field}:{phrase(main_title(title))}"
        # Unscoped too: an existing entry may be credited differently.
        findings.search(entity, query, f"{entity}s by title", titled(entity))
        if scope:
            findings.search(entity, f"{query} AND {scope}",
                            f"the artist's {entity}s by title", titled(entity))
    if scope:
        # Compared here, because MusicBrainz's word splitting misses variants.
        findings.search("release-group", scope, "the artist's release-groups",
                        titled("release-group"))
    elif any(map(is_various, credits)) and loose_terms(title):
        findings.search(
            "release-group",
            f"releasegroup:({loose_terms(title)}) AND arid:{VARIOUS_MBID}",
            "similar Various Artists release-groups", titled("release-group"),
            pages=1, read_all=False)

    for name in artists.values():
        short = re.sub(r"^the\s+", "", name, flags=re.I)
        findings.search("artist",
                        f"artist:{phrase(short)} OR alias:{phrase(short)}",
                        f"for artist {name!r}",
                        lambda item: describe_artist(name, item, ignored))

    return findings.verdict()


def album_hash(album):
    """Identifies the album's contents, apart from the stored check result."""
    content = {key: value for key, value in album.items() if key != "check"}
    text = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def is_recent(when):
    """True if the stored time is within the last CHECK_MAX_AGE."""
    try:
        age = utc_now() - datetime.datetime.fromisoformat(when)
    except (TypeError, ValueError):  # not a time, or one without a zone
        return False
    # A little slack for a clock that has been corrected since.
    return -datetime.timedelta(minutes=5) <= age <= CHECK_MAX_AGE


def require_clear_check(album):
    stored = album.get("check")
    if not isinstance(stored, dict) or stored.get("hash") != album_hash(album):
        problem = "no duplicate check for this version of the album"
    elif stored.get("result") != "clear":
        problem = f"the duplicate check said {stored.get('result')!r}"
    elif not is_recent(stored.get("time")):
        problem = "the duplicate check is more than 24 hours old or undated"
    else:
        return
    raise ValueError(f'{problem}: run "check" first, or use --force once a '
                     "person has confirmed it is not already on MusicBrainz")


def mb_release(mbid):
    """("yes", release group id), ("no", None) or ("unknown", None)."""
    for attempt in range(TRIES):
        back_off(attempt)
        try:
            data = mb_get(f"release/{mbid}", {"inc": "release-groups"})
            return "yes", str(uuid.UUID(data["release-group"]["id"]))
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return "no", None
        except (*FETCH_ERRORS, KeyError, TypeError, AttributeError):
            pass
    return "unknown", None


def lidarr_key():
    """Lidarr's API key, read from its container. Never print it."""
    config = subprocess.run(
        ["docker", "exec", LIDARR_CONTAINER, "cat", "/config/config.xml"],
        capture_output=True, encoding="utf-8", check=True, timeout=30).stdout
    match = re.search(r"<ApiKey>\s*(\w[\w-]*)\s*</ApiKey>", config)
    if not match:
        raise ValueError("no API key in Lidarr's config")
    return match.group(1)


def lidarr_has(release_group):
    """"yes", "no" or "unknown". Only reads from Lidarr."""
    try:
        term = urllib.parse.quote(f"lidarr:{release_group}")
        request = urllib.request.Request(
            f"{LIDARR_API}album/lookup?term={term}",
            headers={"X-Api-Key": lidarr_key()})
        with urllib.request.urlopen(request, timeout=60) as response:
            albums = json.load(response)
        if not isinstance(albums, list):
            return "unknown"
        found = any(a.get("foreignAlbumId") == release_group for a in albums)
        return "yes" if found else "no"
    except (*FETCH_ERRORS, subprocess.SubprocessError, AttributeError):
        return "unknown"


def status(mbid):
    mbid = str(uuid.UUID(mbid))  # ValueError for anything else
    in_mb, release_group = mb_release(mbid)
    print(f"MusicBrainz: {in_mb}")
    if release_group:
        print(f"Lidarr: {lidarr_has(release_group)} "
              f"(release group {release_group})")
    else:
        print("Lidarr: unknown (no release group id from MusicBrainz)")


def queue_path():
    return Path(os.environ.get("MB_QUEUE_FILE")
                or os.path.expanduser(QUEUE_FILE))


def read_queue():
    """{release group id: entry}. ValueError if the file is not a queue."""
    try:
        text = queue_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    queue = json.loads(text)
    if not isinstance(queue, dict) or not all(
            isinstance(entry, dict) and entry.get("release_group") == key
            and all(isinstance(entry.get(field), str) for field in
                    ("release", "folder", "title", "queued"))
            and str(uuid.UUID(key)) == key
            and datetime.datetime.fromisoformat(entry["queued"]).tzinfo
            for key, entry in queue.items()):
        raise ValueError(f"{queue_path()} is not a readable queue")
    return queue


def update_queue(change):
    """Apply change(queue) to the latest queue, safe against other writers."""
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        queue = read_queue()  # a corrupt file raises and is not overwritten
        change(queue)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".",
                                             suffix=".tmp")
        try:
            with open(handle, "w", encoding="utf-8") as output:
                json.dump(queue, output, indent=2, ensure_ascii=False)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def queue_add(new):
    """Queue an entry. Returns the entry the queue then holds."""
    kept = {}

    def change(queue):
        key = new["release_group"]
        old = queue.get(key, {})
        # The same files again: keep what the job knows (held, and why).
        if (old.get("release"), old.get("folder")) != (new["release"],
                                                       new["folder"]):
            # What the job has already set going in Lidarr still stands.
            queue[key] = {**{k: old[k] for k in
                             ("added", "importing", "command") if k in old},
                          **new}
        kept.update(queue[key])
    update_queue(change)
    return kept


def library_folder(folder):
    """folder (relative to MUSIC_ROOT, or absolute) as a safe relative path."""
    if not isinstance(folder, str) or not folder.strip():
        raise ValueError('no "folder" for this album')
    root = Path(MUSIC_ROOT).resolve()
    path = (root / folder).resolve()
    if root not in path.parents or not path.is_dir():
        raise ValueError(f"folder {folder!r} is not a folder inside {root}")
    return path.relative_to(root).as_posix()


def enqueue(album, mbid, folder=None):
    """Queue a verified release for the Lidarr job. Raises if it cannot."""
    mbid = str(uuid.UUID(mbid))
    folder = library_folder(folder or album.get("folder"))
    title = album.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("the album has no title")
    release_group = mb_release(mbid)[1]
    if not release_group:
        raise ValueError("MusicBrainz did not give the release group id")
    entry = queue_add({"release": mbid, "release_group": release_group,
                       "folder": folder, "title": title,
                       "queued": utc_now().isoformat()})
    if entry.get("held"):
        print(f"already queued but held: {entry['held']}\nAfter fixing it: "
              f"scripts/mb_lidarr_import.py --retry {release_group}")
        return
    print(f"queued for Lidarr import: {folder} "
          f"(release group {release_group})")


def nfc(text):
    """Text exactly as written, apart from how accents are encoded."""
    if not isinstance(text, str):
        raise ValueError("unreadable release")
    return unicodedata.normalize("NFC", text)


class Comparison:
    """A MusicBrainz release against album.json. Collects the differences.

    A missing or oddly shaped field in the release raises KeyError, TypeError
    or ValueError, so that it is never taken for a match.
    """

    def __init__(self, album):
        self.differences = []
        self.artists = {}  # unlinked credit name -> artist ids found for it
        self.different = different_artists(album)
        self.new = new_artist_entries(album)

    def differ(self, what, ours, theirs):
        self.differences.append(f"{what}: album.json {ours!r}, "
                                f"MusicBrainz {theirs!r}")

    def same(self, what, ours, theirs):
        if ours != theirs:
            self.differ(what, ours, theirs)

    def credits(self, where, ours, theirs):
        if not isinstance(theirs, list):
            raise ValueError("unreadable artist credit")
        if len(ours) != len(theirs):
            self.differ(f"{where} count", [c.get("name") for c in ours],
                        [c["name"] for c in theirs])
            return
        for ours_one, theirs_one in zip(ours, theirs):
            self.credit(where, ours_one, theirs_one)

    def credit(self, where, ours, theirs):
        artist = theirs["artist"]
        found = str(uuid.UUID(artist["id"]))
        name = (ours.get("name") or "").strip()
        mbid = (ours.get("mbid") or "").strip()
        if not mbid and is_various(ours):
            mbid = VARIOUS_MBID
        # A "credit_as" entry is entered under the other name, as on the page.
        entry = self.new.get(artist_key(name), {})
        if not mbid and entry.get("credit_as", "").strip():
            name = entry["credit_as"].strip()
            entry = self.new.get(artist_key(name), {})
        self.same(f"{where} name", nfc(name or artist["name"]),
                  nfc(theirs["name"]))
        self.same(f"{where} join phrase", nfc(ours.get("join") or ""),
                  nfc(theirs["joinphrase"]))
        url = f"https://musicbrainz.org/artist/{found}"
        if found in self.different:
            self.differences.append(
                f"{where}: {theirs['name']!r} is {url}, which is listed in "
                "different_artists as another act")
        if mbid:
            self.same(f"{where} artist id", as_uuid(mbid, where), found)
            return
        self.artists.setdefault(artist_key(name), set()).add(found)
        about = nfc(entry.get("disambiguation") or "").strip()
        theirs_about = nfc(artist["disambiguation"])
        if not about:
            self.differences.append(
                f"{where}: cannot tell whether {url} is the right {name!r}: "
                "add its mbid to the credit after checking its page")
            return
        self.same(f"{where} artist name ({url})", nfc(name),
                  nfc(artist["name"]))
        self.same(f"{where} artist disambiguation ({url})", about,
                  theirs_about)

    def release(self, album, mbid, data):
        self.same("release id", mbid, data["id"])
        self.same("release title", nfc(album["title"]), nfc(data["title"]))

        month, day = (date_part(album, "month", 12),
                      date_part(album, "day", 31))
        date = str(album.get("year") or "????")
        if month or day:
            date += f"-{month:02}" if month else "-??"
        if day:
            date += f"-{day:02}"
        # MusicBrainz leaves "date" out, or empty, when there is none.
        self.same("date", "" if date == "????" else date,
                  data.get("date") or "")

        def gtin(barcode):  # a UPC and its EAN form differ by leading zeros
            return barcode.lstrip("0")

        ours = (barcode_digits(album["barcode"])
                if album.get("barcode") else "")
        theirs = data["barcode"]  # null or "" when there is none
        theirs = "" if theirs is None else nfc(theirs)
        if gtin(ours) != gtin(theirs):
            self.differ("barcode", ours, theirs)

        if album.get("country"):
            theirs = data["country"]  # null when there is none
            self.same("country", album["country"],
                      "" if theirs is None else nfc(theirs))

        release_credits = album.get("artist_credits") or []
        self.credits("release artist", release_credits, data["artist-credit"])

        media = data["media"]
        if len(media) != 1:
            self.differ("number of media", 1, len(media))
            return
        medium = media[0]
        if medium.get("pregap") or medium.get("data-tracks"):
            self.differences.append("the release has a pregap or data tracks")
        tracks, wanted = medium["tracks"], album["tracks"]
        if not isinstance(tracks, list):
            raise ValueError("unreadable track list")
        if not len(wanted) == len(tracks) == medium["track-count"]:
            self.differ("track count", len(wanted), medium["track-count"])
        for position, (ours, theirs) in enumerate(zip(wanted, tracks), 1):
            self.track(position, ours, theirs, release_credits)

        for name, ids in self.artists.items():
            if len(ids) > 1:
                self.differences.append(
                    f"{name!r} is more than one artist: "
                    + ", ".join(sorted(ids)))

    def track(self, position, ours, theirs, release_credits):
        where = f"track {position}"
        self.same(f"{where} position", position, theirs["position"])
        if ours.get("number"):
            self.same(f"{where} number", str(ours["number"]),
                      theirs["number"])
        self.same(f"{where} title", nfc(ours["title"]), nfc(theirs["title"]))
        recording = theirs["recording"]
        # The wrong recording can sit under a correct track.
        for what, found in ((where, theirs),
                            (f"{where} recording", recording)):
            if found is recording:
                self.same(f"{what} title", nfc(ours["title"]),
                          nfc(found["title"]))
            self.length(what, ours, found["length"])
        # With none of its own, a track was entered with the release's.
        credits = ours.get("artist_credits") or release_credits
        self.credits(f"{where} credit", credits, theirs["artist-credit"])
        self.credits(f"{where} recording credit", credits,
                     recording["artist-credit"])

    def length(self, what, ours, length):
        if length is not None and type(length) is not int:  # null: none there
            raise ValueError("unreadable length")
        if ours.get("length_ms") and (
                length is None
                or abs(length - int(ours["length_ms"])) > LENGTH_SLACK_MS):
            self.differ(f"{what} length", ours["length_ms"], length)


def mb_release_details(mbid):
    """The release with its tracks and credits, or None if not to be had."""
    for attempt in range(TRIES):
        back_off(attempt)
        try:
            return mb_get(f"release/{mbid}",
                          {"inc": "artist-credits+recordings"})
        except urllib.error.HTTPError as error:
            if error.code == 404:
                print("MusicBrainz has no release with that id")
                return None
        except FETCH_ERRORS:
            pass
    print("could not read the release from MusicBrainz")
    return None


def verify(album, mbid):
    """Compare the release with album.json. Prints the differences.

    Returns "ok", "differs" or "unknown". Only reads.
    """
    mbid = str(uuid.UUID(mbid))  # ValueError for anything else
    seed_fields(album)  # ValueError for an album that could not have been sent
    new_artist_entries(album)  # and for a bad new_artists
    data = mb_release_details(mbid)
    if data is None:
        return "unknown"
    comparison = Comparison(album)
    try:
        comparison.release(album, mbid, data)
        unreadable = False
    except (KeyError, TypeError, ValueError, AttributeError):
        unreadable = True
    for line in comparison.differences:
        print(line)
    if unreadable:
        print("could not read all of the release")
        return "unknown"
    return "differs" if comparison.differences else "ok"


def write_album(path, album):
    """Replace album.json in one step, so research cannot be half written."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(album, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    os.replace(temporary, path)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, source in (("draft", "folder"), ("page", "album")):
        command = commands.add_parser(name)
        command.add_argument(source, type=Path)
        command.add_argument("-o", "--output", type=Path,
                             required=name == "draft")
        if name == "page":
            command.add_argument(
                "--publish", action="store_true",
                help=f"put the page at {PUBLISH_URL}")
            command.add_argument(
                "--force", action="store_true",
                help="make the page without a clear duplicate check")
    commands.add_parser("check").add_argument("album", type=Path)
    command = commands.add_parser("verify")
    command.add_argument("album", type=Path)
    command.add_argument("release_mbid")
    commands.add_parser("status").add_argument("release_mbid")
    command = commands.add_parser("queue")
    command.add_argument("album", type=Path)
    command.add_argument("release_mbid")
    command.add_argument("--folder", help=f"the files, under {MUSIC_ROOT}")
    args = parser.parse_args(argv)
    if args.command == "page" and not (args.output or args.publish):
        parser.error("page needs -o or --publish")

    try:
        if args.command == "status":
            status(args.release_mbid)
            return
        if args.command == "draft":
            album = draft(args.folder)
            text = json.dumps(album, indent=2, ensure_ascii=False) + "\n"
        else:
            album = json.loads(args.album.read_text(encoding="utf-8"))
            if not isinstance(album, dict):
                raise ValueError(f"{args.album} is not an album object")
        if args.command == "verify":
            result = verify(album, args.release_mbid)
            print(f"verify: {result}")
            if result != "ok":
                sys.exit(1)
            unpublish(album)
            try:
                enqueue(album, args.release_mbid)
            except (OSError, ValueError) as error:
                print(f"warning: not queued for Lidarr import: {error} "
                      '(use "mb_seed.py queue")')
            return
        if args.command == "queue":
            enqueue(album, args.release_mbid, args.folder)
            return
        if args.command == "check":
            started = utc_now().isoformat()
            result = check(album)
            album["check"] = {"result": result, "time": started,
                              "hash": album_hash(album)}
            write_album(args.album, album)
            print(f"check: {result}")
            if result != "clear":
                sys.exit(1)
            return
        if args.command == "page":
            fields = seed_fields(album)
            if not args.force:
                require_clear_check(album)
            text = render_page(fields, album["title"],
                               *new_artist_links(album))
            if args.publish:
                path = publish(album["title"], text)
                print(f"published {path} as {PUBLISH_URL}{path.name}")
                if not args.output:
                    return
        # "x": a draft must not wipe an album.json someone has researched.
        mode = "x" if args.command == "draft" else "w"
        with args.output.open(mode, encoding="utf-8") as output:
            output.write(text)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"error: {error}")

    print(f"wrote {args.output}")
    if args.command == "draft":
        for item in album["needs_review"]:
            print(f"needs review: {item}")


if __name__ == "__main__":
    main()
