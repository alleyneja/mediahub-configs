"""Is this download the song we asked for? (#92)

Shared by fingerprint.py (AcoustID results) and processing.py (YouTube titles).
Pure functions, no I/O: tests in test_match_guard.py.

Why it exists: upstream accepted any file whose best AcoustID score was >= 0.98
"despite MBID mismatch". That score says how sure AcoustID is about *which*
recording the audio is, not whether it is the one we wanted, so any well-known
song passed: Ye "GOOD Morning Luv" became Rayburn Anthony's "Good Morning Love",
"Chicago" became the band Chicago's "25 or 6 to 4". 50 such wrong songs were in
the library on Dec 3 2026.
"""
import difflib
import re
import unicodedata

TITLE_RATIO = 0.85   # "Love U 4 Life" vs "Love You for Life" passes, "27 Summers" vs "Summers" does not
ARTIST_RATIO = 0.75  # one-letter spelling variants: MusicBrainz "Pati" vs Lidarr "Pali"

# Words that say nothing about who the artist is: "Lil Wayne" must not match "Lil Baby".
_GENERIC = {
    "the", "and", "a", "an", "of", "feat", "ft", "featuring", "with", "x", "vs",
    "lil", "little", "big", "young", "dj", "mc", "king", "queen", "boys", "girls",
    "band", "orchestra", "his", "her", "their", "trio", "quartet", "quintet",
    "singers", "group", "choir", "brothers", "sisters", "family", "crew", "mr", "ms",
}
# Words YouTube uploads add to a title that are not part of the song's name.
_UPLOAD_NOISE = re.compile(
    r"\b(official|audio|video|music|lyrics?|lyric video|visuali[sz]er|hq|hd|4k|"
    r"remaster(?:ed)?|explicit|clean|topic|full song|out now)\b"
)


def norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


# Textspeak in song titles: "Love U 4 Life" is "Love You for Life".
_TEXTSPEAK = {"u": "you", "ur": "your", "4": "for", "2": "to", "n": "and", "luv": "love",
              "tha": "the", "da": "the", "r": "are", "b": "be", "ya": "you"}


def core_title(title):
    """Song name without bracketed tags or a featured-artist tail."""
    title = re.sub(r"[(\[{].*?[)\]}]", " ", title or "")
    title = re.split(r"\s(?:feat\.?|ft\.?|featuring|with)\s", title, maxsplit=1, flags=re.I)[0]
    return " ".join(_TEXTSPEAK.get(w, w) for w in norm(title).split())


# Version markers: "Forever (live at Tokyo Dome)" is not "Forever" (#95). Words that
# only say which master or credit it is (remastered, feat., album version) are not here.
_VERSION_WORDS = {
    "remix": "mix", "remixed": "mix", "mix": "mix", "live": "live", "demo": "demo",
    "acoustic": "acoustic", "instrumental": "instrumental", "session": "session",
    "sessions": "session", "unplugged": "unplugged", "extended": "extended",
    "radio": "radio", "edit": "edit", "reprise": "reprise", "dub": "dub",
    "rough": "rough", "karaoke": "karaoke", "cappella": "cappella", "cover": "cover",
}


def version_tags(title, own_words=()):
    """Version markers in a title, bracketed or not: {"mix"}, {"live"}, ...
    own_words are words of the song's own name ("Live Forever") and never count."""
    text = re.sub(r"\bre[\s\-\u2010-\u2015]+mix", "remix", (title or "").lower())
    return {_VERSION_WORDS[w] for w in norm(text).split()
            if w in _VERSION_WORDS and w not in own_words}


def same_version(want, got, strip=()):
    """True unless one title carries a version marker the other lacks, in either
    direction. strip: artist names to ignore in the candidate ("Live", "The Mix")."""
    own = set(norm(core_title(want)).split())
    for a in strip:
        got = re.sub(rf"(?i)(^|\W){re.escape(a)}(\W|$)", " ", got or "")
    return version_tags(want, own) == version_tags(got, own)


def _close(a, b, ratio):
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= ratio


def titles_close(want, got):
    """Same song name, allowing small spelling differences."""
    a, b = core_title(want), core_title(got)
    return bool(a and b) and _close(a, b, TITLE_RATIO) and same_version(want, got)


def _artist_words(text):
    return {w for w in norm(text).split() if w not in _GENERIC and len(w) > 1}


def artists_close(want, got):
    """Do two artist credits share a real name word? ("Frank Sinatra" vs
    "Frank Sinatra, Axel Stordahl" yes; "Ye" vs "Rayburn Anthony" no)."""
    a, b = _artist_words(want), _artist_words(got)
    for x in a:
        for y in b:
            if x == y or (min(len(x), len(y)) >= 4 and _close(x, y, ARTIST_RATIO)):
                return True
    return False


def recording_artists(recording):
    return ", ".join(a.get("name", "") for a in recording.get("artists") or [])


def close_recording(results, want_title, want_artist, min_score):
    """First AcoustID recording, on a result scoring >= min_score, whose title and
    artist both match what we asked for. Looks at every recording, not just the
    best: a fingerprint is often linked to covers and compilations too, so the
    best one can be "Bing Crosby" while Sinatra's own is also listed.
    Returns (result, recording) or None."""
    for result in results or []:
        if result.get("score", 0.0) < min_score:
            continue
        for rec in result.get("recordings") or []:
            if (titles_close(want_title, rec.get("title", ""))
                    and artists_close(want_artist, recording_artists(rec))):
                return result, rec
    return None


def upload_names_track(track_title, upload_title, artists=()):
    """Does a YouTube upload's title plausibly name this track? Used only when
    AcoustID knows nothing about the audio. "Yugo Se Shapit Manav" does not name
    "YUGO"; "Game ft. Lil Wayne - Martians vs. Goblins" names "Martians vs. Goblins".
    """
    if not core_title(track_title):
        return True  # nothing to compare: don't block
    if not same_version(track_title, upload_title, strip=artists):
        return False  # a live/remix/demo upload for a studio track, or the reverse (#95)
    # The track's name in its usual forms: "Paddington Freestyle", "Mi Burrito Sabanero"
    # (before " - Tuki Tuki"), "Pienso en tu mira" (after "CAP.III CELOS:").
    wants = {core_title(track_title), norm(track_title)}
    for part in re.split(r"\s[-–—]\s|:\s", track_title or ""):
        if len(core_title(part)) >= 4:
            wants.add(core_title(part))
    wants |= {" ".join(_UPLOAD_NOISE.sub(" ", w).split()) for w in list(wants)}
    wants.discard("")
    pieces = re.split(r"\s[-–—|:]\s|\s[-–—]|[-–—]\s", upload_title or "")
    pieces.append(upload_title or "")
    drop = [norm(a) for a in artists if norm(a)]
    for piece in pieces:
        for got in {core_title(piece), norm(piece)}:
            for a in drop:
                got = re.sub(rf"(^| ){re.escape(a)}( |$)", " ", got)
            for g in {" ".join(got.split()), " ".join(_UPLOAD_NOISE.sub(" ", got).split())}:
                if not g:
                    continue
                for w in wants:
                    if _close(w, g, TITLE_RATIO) or (
                            len(w) >= 4 and re.search(rf"(^| ){re.escape(w)}( |$)", g)
                            and len(g) <= len(w) * 2 + 8):
                        return True
    return False


def too_long(real_sec, expected_sec, tolerance, title=""):
    """Reason a downloaded file runs long, or "" if acceptable (#95).

    Catches a music-video intro or outro on the right song: YouTube's *listed*
    length can match MusicBrainz while the stream served is 10-30 s longer.
    A version-tagged title (live, extended, remix...) gets 10% extra, since those
    recordings run long more often and MusicBrainz lengths are rougher for them.
    """
    if real_sec <= 0 or expected_sec <= 0:
        return ""
    allowed = tolerance + (expected_sec * 0.10 if version_tags(title) else 0)
    if real_sec > expected_sec + allowed:
        return (f"file is {real_sec:.0f}s, longer than the expected"
                f" {expected_sec:.0f}s (intro/outro or a different cut)")
    return ""
