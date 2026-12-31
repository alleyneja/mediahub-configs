#!/usr/bin/env python3
"""Prepare a pre-filled MusicBrainz "Add release" form. It never submits anything.

  mb_seed.py draft FOLDER -o album.json   read tags and durations from the files
  (research the album, add "sources", settle and empty "needs_review")
  mb_seed.py page album.json -o page.html a person opens this, checks and submits

The data becomes public, so unknown fields are omitted, never guessed.
Field names: https://musicbrainz.org/doc/Development/Seeding/Release_Editor
"""
import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

RELEASE_ADD_URL = "https://musicbrainz.org/release/add"
VARIOUS = "Various Artists"
VARIOUS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
AUDIO_SUFFIXES = {".aac", ".aiff", ".alac", ".flac", ".m4a", ".mp3", ".ogg",
                  ".opus", ".wav", ".wma"}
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
    # Without a join phrase MusicBrainz runs the names together ("AB").
    if not all(c.get("join") for c in credits[:-1]):
        raise ValueError(f'{where}: every artist credit but the last needs a '
                         '"join" such as " & "')
    fields = []
    for index, credit in enumerate(credits):
        base = f"{prefix}artist_credit.names.{index}."
        for key, value in (("mbid", credit.get("mbid")),
                           ("name", credit.get("name")),
                           ("artist.name", credit.get("name")),
                           ("join_phrase", credit.get("join"))):
            if value:
                fields.append((base + key, value))
    return fields


def edit_note(sources):
    return ("Prepared by Claude (AI). The submitter reviewed it before "
            "submitting.\n\nSources:\n" + "\n".join(sources))


def seed_fields(album):
    """Form fields for an album. Raises ValueError if it is not ready."""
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
    add("barcode", album.get("barcode"))
    add("events.0.date.year", album.get("year"))
    add("events.0.country", album.get("country"))
    add("labels.0.name", album.get("label"))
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


def render_page(fields, title):
    """A local HTML page whose button POSTs the fields to MusicBrainz."""
    inputs = "\n".join(
        f'<input type="hidden" name="{html.escape(name)}" '
        f'value="{html.escape(value)}">'
        for name, value in fields)
    heading = html.escape(title)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Add to MusicBrainz: {heading}</title>
</head>
<body>
<h1>{heading}</h1>
<p>This opens MusicBrainz's "Add release" form, already filled in. Nothing is
saved until you check every field there and click "Enter edit" yourself.</p>
<form action="{RELEASE_ADD_URL}" method="post" enctype="multipart/form-data" accept-charset="utf-8">
{inputs}
<button type="submit">Open in MusicBrainz</button>
</form>
</body>
</html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, source in (("draft", "folder"), ("page", "album")):
        command = commands.add_parser(name)
        command.add_argument(source, type=Path)
        command.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "draft":
            album = draft(args.folder)
            text = json.dumps(album, indent=2, ensure_ascii=False) + "\n"
        else:
            album = json.loads(args.album.read_text(encoding="utf-8"))
            text = render_page(seed_fields(album), album["title"])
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
