"""Never re-download a track whose file is already on disk (Dec 31 2026).

A Lidarr metadata refresh can replace an album's tracks or edition and unlink its files.
They stay on disk, the tracks show missing, and the downloader fetched them all again
(Don Toliver "NITROUS", Beyoncé "HOMECOMING"). Before a download, processing.py asks this
module about the artist's untracked files:

  clear match  link it in Lidarr (ManualImport), do not download
  unsure       right title, but length/version differs or several fit: do not download, report
  no match     download as before
  GuardError   Lidarr or the disk could not be read: download nothing for this album now

match() and everything above "Disk and Lidarr" is pure. find()/link() take the Lidarr
request function as an argument, so test_disk_guard.py runs on the host.
Design: docs/superpowers/specs/2026-12-31-ytdl-disk-guard-design.md
"""
import os
import re
import time
import unicodedata
from collections import namedtuple

TOLERANCE = 3.0  # seconds between the file and the length Lidarr lists
AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".opus", ".ogg", ".aac", ".wav", ".wma", ".ape", ".aiff", ".wv")
VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"

# links: [(track, file)]; unsure: [(track, file, reason)]; not_free: rel paths of clear matches
# that could not be linked only because nothing shows they belong to nobody
Plan = namedtuple("Plan", "links unsure not_free")
NOT_FREE = "may be linked to another artist"


class GuardError(Exception):
    """The check could not be made, so nothing may be downloaded on its strength."""


# ---- Titles ----

def norm(text):
    """Lowercase words. Latin accents go; other scripts keep their marks and letters."""
    text = unicodedata.normalize("NFKD", text or "")
    text = re.sub(r"[\u0300-\u036f]", "", text)
    text = unicodedata.normalize("NFC", text).casefold().replace("&", " and ")
    text = re.sub(r"['’‘ʼ`´]", "", text)
    text = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text)
    return " ".join("part" if w == "pt" else w for w in text.split())


_MARKERS = re.compile(
    r"\b(live|(?:re ?)?mix(?:e[sd])?|acoustic|unplugged|instrumentals?|demos?|clean|sped up|slowed|"
    r"reverb|nightcore|karaoke|a ?cappella|sessions?|edit|extended|reprise|dub|cover|rough|version|"
    r"alternate|take|mono|stereo|orchestral|stripped|chopped|screwed|radio|club|concert|tour)\b")
# Qualifiers that do not name another recording.
_HARMLESS = re.compile(
    r"(?:(?:feat|ft|featuring|prod|produced by)\b.*|explicit(?: version)?|album version|original version|"
    r"bonus(?: track)?|(?:\d{4} )?(?:digital(?:ly)? )?remaster(?:ed)?(?: \d{4})?(?: version)?)")
_PART = re.compile(r"(?:part|vol|volume|no|chapter|act) \w+")
# Every album has one: the same title on another album is another track.
_GENERIC = re.compile(r"(?:the )?(?:intro|outro|interlude|skit|prelude|introduction|untitled|overture|"
                      r"opening|finale|reprise|hidden track|bonus track)(?: \d+)?")
_FEAT_TAIL = re.compile(r"\s(?:feat\.?|ft\.?|featuring)\s.*$", re.I)


def _names_album(qualifier, album):
    """"Homecoming Live" on "HOMECOMING: THE LIVE ALBUM" only repeats the album's name.
    It takes a version marker plus a word of the name: not a bare "live", and not
    "Intro (The Warm Up)", where the album's name is what tells the intro from others."""
    words = [w for w in qualifier.split() if w not in ("bonus", "track")]
    own = set(norm(album).split())
    return bool(_MARKERS.search(qualifier)) and set(words) <= own and any(
        len(w) > 3 and not _MARKERS.fullmatch(w) for w in words)


def parse_title(title, album="", artist=""):
    """(base title, qualifiers that matter). "Deja Vu (feat. X) - Live" -> ("deja vu", {"live"})"""
    rest, qualifiers = title or "", []
    while True:
        m = re.search(r"[(\[{]([^()\[\]{}]*)[)\]}]", rest)
        if not m:
            break
        qualifiers.append(norm(m.group(1)))
        rest = rest[:m.start()] + " " + rest[m.end():]
    segments = [norm(_FEAT_TAIL.sub("", s)) for s in re.split(r"\s[-–—]\s", rest)]
    segments = [s for s in segments if s]
    if len(segments) > 1 and artist and segments[0] == norm(artist):
        segments = segments[1:]
    base = segments[0] if segments else ""
    qualifiers = [q for q in segments[1:] + qualifiers if q]
    base = " ".join([base] + [q for q in qualifiers if _PART.fullmatch(q)]).strip()
    qualifiers = {q for q in qualifiers if not _PART.fullmatch(q)}
    if not base:  # "(interlude)": all there is
        return norm(title), frozenset()
    return base, frozenset(q for q in qualifiers
                           if not _HARMLESS.fullmatch(q) and not _names_album(q, album))


def compare_titles(want, got, album="", artist=""):
    """("clear"|"unsure"|"none", reason). album is the wanted track's album."""
    if norm(want) and norm(want) == norm(got):
        return "clear", ""
    want_base, want_q = parse_title(want, album, artist)
    got_base, got_q = parse_title(got, album, artist)
    if not want_base or want_base != got_base:
        return "none", ""
    if want_q == got_q:
        return "clear", ""
    extra = want_q ^ got_q
    if any(_MARKERS.search(q) for q in extra):
        return "unsure", "version differs"
    if want_q - got_q and got_q - want_q:
        return "none", ""  # "Symphony - Allegro" and "Symphony - Andante" are two pieces
    return "unsure", "title differs"


def name_title(path):
    """(title, numbered) from "NN - Title" or "Artist - Album - NN - Title"."""
    stem = os.path.splitext(os.path.basename(path))[0]
    m = (re.match(r"(?:.*\s-\s)?(?:\d{1,2}-)?\d{1,3}\s-\s(.+)$", stem)
         or re.match(r"\d{1,3}[.)_]\s*(.+)$", stem))
    return (m.group(1), True) if m else (stem, False)


# ---- Matching ----

def _seconds(track):
    try:
        return float(track.get("duration") or 0) / 1000.0
    except (TypeError, ValueError):
        return 0.0


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _album_names(file):
    """The album(s) a file says it belongs to: its tag and its folder, without the year."""
    folder = re.sub(r"\s*\(\d{4}\)$", "", file["rel"].split("/")[0]) if "/" in file["rel"] else ""
    return [n for n in (file.get("album"), folder) if n and norm(n)]


def _compare(track, file, tracks, album, artist, various):
    """Judge one untracked file against one track of the album."""
    title = track.get("title") or ""
    from_name, numbered = name_title(file["rel"])
    if file.get("title"):
        verdict, why = compare_titles(title, file["title"], album, artist)
        if numbered:
            by_name = compare_titles(title, from_name, album, artist)
            if verdict != by_name[0]:
                verdict, why = "unsure", by_name[1] or why or "tag and file name disagree"
    else:
        verdict, why = compare_titles(title, from_name, album, artist)
    if verdict == "none":
        return "none", ""

    names = _album_names(file)
    same_album = bool(names) and all(norm(n) == norm(album) for n in names)
    if not same_album and (various or _GENERIC.fullmatch(parse_title(title, album, artist)[0])):
        return "none", ""  # another compilation's "Hello" is anybody's; so is another "Intro"
    if verdict == "unsure":
        return verdict, why

    # Perhaps another take, and Lidarr would later move it out from among that album's files.
    if not same_album:
        return "unsure", "not in this album's folder and tags"
    want, have = _seconds(track), file.get("length") or 0
    if want <= 0 or have <= 0:
        return "unsure", "length unknown"
    if abs(want - have) > TOLERANCE:
        return "unsure", f"length differs: file {have:.0f}s, Lidarr {want:.0f}s"

    # Two tracks of this album with the same title and about the same length: only the
    # track number can say which one this file is.
    twins = [t for t in tracks if t is not track and t.get("id") != track.get("id")
             and abs(_seconds(t) - want) <= 2 * TOLERANCE
             and compare_titles(title, t.get("title"), album, artist)[0] == "clear"]
    if twins:
        discs = {_int(t.get("mediumNumber")) or 1 for t in tracks}
        number = _int(track.get("trackNumber"))
        if not (number and file.get("track") == number and (
                len(discs) == 1 or file.get("disc") == (_int(track.get("mediumNumber")) or 1))):
            return "unsure", "the album repeats this title"
    return "clear", ""


def _pick(track, files):
    """(file, "") or (one of them, reason). files are all clear matches for track."""
    lengths = [f["length"] for f in files]
    if max(lengths) - min(lengths) > TOLERANCE:
        return None, "several copies with different lengths"
    rank = lambda f: (bool(f.get("lossless")), f.get("bitrate") or 0)
    best = max(map(rank, files))
    top = [f for f in files if rank(f) == best]
    return (top[0], "") if len(top) == 1 else (None, "several equally good copies")


def match(wanted, tracks, files, album, artist="", various=False):
    """Plan for the `wanted` tracks of an album.

    wanted: the tracks about to be downloaded (Lidarr dicts). tracks: all of the album's.
    files: the artist's untracked files: rel (path inside the artist folder), title, album,
    track, disc (tags, may be empty), length (s), lossless, bitrate (kbps), free (known to
    be linked to no artist; only such a file is linked), owner (why it is not free).
    """
    judged = {}
    for track in tracks:
        for file in files:
            verdict = _compare(track, file, tracks, album, artist, various)
            if verdict[0] != "none":
                judged.setdefault(id(track), []).append((file, *verdict))

    links, unsure, used, not_free = [], [], set(), set()
    settled = set()  # files that are plainly some track of this album
    for track in tracks:
        settled |= {f["rel"] for f, v, _ in judged.get(id(track), []) if v == "clear"}
    for track in wanted:
        fits = [f for f, v, _ in judged.get(id(track), []) if v == "clear" and f["rel"] not in used]
        clear = [f for f in fits if f.get("free")]
        not_free |= {f["rel"] for f in fits if not f.get("free")}
        if clear:
            file, why = _pick(track, clear)
            if file and track.get("id"):
                links.append((track, file))
                used.add(file["rel"])
            else:
                unsure.append((track, file or clear[0], why or "Lidarr gave no track id"))
            continue
        if fits:
            unsure.append((track, fits[0], fits[0].get("owner") or NOT_FREE))
            continue
        # A file already known to be another track ("Song (live)" for "Song") is no evidence.
        maybe = [(f, why) for f, _, why in judged.get(id(track), []) if f["rel"] not in settled]
        if maybe:
            want = _seconds(track)
            unsure.append((track, *min(maybe, key=lambda m: abs((m[0].get("length") or 0) - want))))
    return Plan(links, unsure, not_free)


# ---- Disk and Lidarr ----

_MP3 = {320: 4, 256: 3, 224: 34, 192: 1, 160: 5, 128: 22, 112: 33, 96: 23, 80: 24, 64: 25}
_AAC = {320: 11, 256: 10, 192: 9}
_LOSSLESS = {"flac": (6, 21, "FLAC"), "alac": (7, 37, "ALAC"), "wav": (13, 13, "WAV"),
             "ape": (35, 35, "APE"), "wv": (36, 36, "WavPack")}


def quality(codec, kbps, bits, vbr=False):
    """Lidarr's QualityModel for a file. Asking Lidarr (GET manualimport) reads and matches the
    whole folder: 42 s for 80 files, past the app's 30 s request limit."""
    qid, name = 0, "Unknown"
    if codec in _LOSSLESS:
        normal, hires, name = _LOSSLESS[codec]
        qid = hires if bits >= 24 else normal
        name += " 24bit" if qid != normal else ""
    elif codec == "mp3" and vbr:
        qid, name = (2, "MP3-VBR-V0") if kbps >= 220 else (8, "MP3-VBR-V2")
    elif codec in ("mp3", "m4a"):
        table, label = (_MP3, "MP3") if codec == "mp3" else (_AAC, "AAC")
        step = next((k for k in sorted(table, reverse=True) if kbps >= k - 2), None)
        if step:
            qid, name = table[step], f"{label}-{step}"
    return {"quality": {"id": qid, "name": name}, "revision": {"version": 1, "real": 0, "isRepack": False}}


def read_file(path):
    """Tags and properties of an audio file. A damaged file comes back without a length
    (never a clear match); one that cannot be read at all raises OSError."""
    import mutagen  # in the app image; not needed by the matching rules

    with open(path, "rb") as f:
        f.read(1)
    info = {"title": "", "album": "", "track": 0, "disc": 0, "length": 0.0, "bitrate": 0,
            "lossless": False, "quality": quality("", 0, 0)}
    try:
        audio = mutagen.File(path, easy=True)
    except mutagen.MutagenError as e:
        if any(isinstance(x, OSError) for x in (e.__cause__, e.__context__, *e.args)):
            raise OSError(f"{path}: {e}") from e
        return info
    except Exception:
        return info
    if audio is None or audio.info is None:
        return info

    def tag(key):
        try:
            value = (audio.tags or {}).get(key) or [""]
        except (KeyError, ValueError):
            return ""
        return str(value[0] if isinstance(value, list) else value).strip()

    props = audio.info
    codec = os.path.splitext(path)[1].lower().lstrip(".")
    if "alac" in str(getattr(props, "codec", "")).lower():
        codec = "alac"
    kbps = int(getattr(props, "bitrate", 0) or 0) // 1000
    vbr = str(getattr(props, "bitrate_mode", "")).upper().endswith(("VBR", "ABR"))
    bits = int(getattr(props, "bits_per_sample", 0) or 0)
    info.update(title=tag("title"), album=tag("album"),
                track=_int(tag("tracknumber").split("/")[0]), disc=_int(tag("discnumber").split("/")[0]),
                length=float(getattr(props, "length", 0) or 0), bitrate=kbps,
                lossless=codec in _LOSSLESS or codec == "aiff", quality=quality(codec, kbps, bits, vbr))
    return info


def _ask(request, *args, **kw):
    res = request(*args, **kw)
    if res is None or (isinstance(res, dict) and "error" in res):
        raise GuardError(f"Lidarr {args[0].split('?')[0]}: {(res or {}).get('error', 'no answer')}")
    return res


def untracked_files(artist, request, music_root, read=read_file):
    """Audio files in the artist's folder that Lidarr does not track.

    The folder is mounted at different places: Lidarr's artist path (/data/music/X) is
    <music_root>/X here. Paths are compared relative to it. "Not tracked" is per artist: a
    file in this folder can be linked to another artist (Big Sean's "Mercy" in Ye's folder),
    so each file also says whether it is free: in Lidarr's unmapped list. Some free files are
    in no list at all (see find).
    """
    lidarr_dir = (artist.get("path") or "").rstrip("/")
    if not lidarr_dir:
        raise GuardError("Lidarr gave no folder for this artist")

    def inside(endpoint):
        return {unicodedata.normalize("NFC", f["path"][len(lidarr_dir) + 1:])
                for f in _ask(request, endpoint) if (f.get("path") or "").startswith(lidarr_dir + "/")}
    tracked = inside(f"trackfile?artistId={artist['id']}")
    unmapped = inside("trackfile?unmapped=true")
    here = os.path.join(music_root, os.path.basename(lidarr_dir))

    def stop(error):
        raise error
    try:
        if not os.listdir(music_root):
            raise GuardError(f"{music_root} is empty: library not mounted?")
        if not os.path.isdir(here):
            if tracked:
                raise GuardError(f"{here} not found, but Lidarr has files there")
            return []
        found = []
        for folder, _, names in os.walk(here, onerror=stop):
            for name in sorted(names):
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, here)
                key = unicodedata.normalize("NFC", rel)
                if name.lower().endswith(AUDIO_EXTS) and not name.startswith(".") and key not in tracked:
                    found.append({**read(path), "rel": rel, "free": key in unmapped})
        return found
    except OSError as e:
        raise GuardError(f"cannot read the library: {e}") from e


def owned_paths(request):
    """Every path Lidarr has linked to any artist. One request per artist (778: about 40 s)."""
    artists = _ask(request, "artist")
    if not isinstance(artists, list) or not artists:
        raise GuardError("Lidarr listed no artists")
    owned = set()
    for artist in artists:
        files = _ask(request, f"trackfile?artistId={artist['id']}")
        if not isinstance(files, list):
            raise GuardError("Lidarr gave no file list for an artist")
        owned |= {unicodedata.normalize("NFC", f["path"]) for f in files}
    return owned


def find(album, tracks, wanted, request, music_root, read=read_file):
    """Look for the wanted tracks on disk. Returns a Plan; raises GuardError.

    A clear match that Lidarr does not list as unmapped (the HOMECOMING and NITROUS originals)
    is free only if no artist has it; that is asked afresh, and only when it matters. If the
    question cannot be answered in full the file is held.
    """
    artist = album["artist"]
    files = untracked_files(artist, request, music_root, read)

    def plan():
        return match(wanted, tracks, files, album.get("title") or "", artist.get("artistName") or "",
                     various=artist.get("foreignArtistId") == VARIOUS_ARTISTS)
    first = plan()
    if not first.not_free:
        return first
    try:
        owned, problem = owned_paths(request), ""
    except Exception as e:  # any surprise here must end in "hold"
        owned, problem = set(), f"could not check whether another artist has it: {e}"
    lidarr_dir = artist["path"].rstrip("/")
    for file in files:
        if file["rel"] in first.not_free:
            taken = unicodedata.normalize("NFC", f"{lidarr_dir}/{file['rel']}") in owned
            file["free"] = not problem and not taken
            file["owner"] = problem or ("linked to another artist in Lidarr" if taken else "")
    return plan()


def link(album, plan, request, stopped=lambda: False, sleep=time.sleep, wait=900):
    """Link the plan's clear matches in Lidarr. Returns the ids of the tracks that now have
    a file (checked afterwards, not assumed); raises GuardError."""
    if not plan.links:
        return set()
    release = next((r["id"] for r in album.get("releases") or [] if r.get("monitored")), None)
    if not release:
        raise GuardError("the album has no selected edition to link to")
    artist = album["artist"]
    files = [{"path": f"{artist['path'].rstrip('/')}/{file['rel']}", "artistId": artist["id"],
              "albumId": album["id"], "albumReleaseId": release, "trackIds": [track["id"]],
              "quality": file.get("quality") or quality("", 0, 0), "indexerFlags": 0,
              "disableReleaseSwitching": True} for track, file in plan.links]
    command = _ask(request, "command", method="POST",
                   data={"name": "ManualImport", "files": files, "importMode": "move"})
    for _ in range(max(1, wait // 5)):  # may queue behind a library rescan
        status = _ask(request, f"command/{command['id']}").get("status")
        if status in ("completed", "failed", "aborted", "cancelled", "orphaned"):
            break
        if stopped():
            raise GuardError("stopped while Lidarr was linking")
        sleep(5)
    else:
        raise GuardError("Lidarr did not finish linking in time")
    have = {t["id"] for t in _ask(request, f"track?albumId={album['id']}") if t.get("hasFile")}
    return {track["id"] for track, _ in plan.links} & have
