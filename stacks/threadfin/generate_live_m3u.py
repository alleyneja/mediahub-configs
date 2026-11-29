#!/usr/bin/env python3
"""
Generates a curated live-only M3U from the Xtream Codes API.
Run this script to refresh the channel list (cron refreshes daily at 4am).
"""
import json
import os
import tempfile
import urllib.request


def _load_env_file(path):
    """Cron invokes this script directly, with no docker-compose env_file to lean on."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


_load_env_file(os.path.join(os.path.dirname(os.path.realpath(__file__)), ".env"))

USERNAME = os.environ["IPTV_USERNAME"]
PASSWORD = os.environ["IPTV_PASSWORD"]
HOST = "http://link4tv.cc:80"
OUTPUT = "/srv/docker/threadfin/conf/live_only.m3u"
# Always-direct copy for the measurement scripts (livetv-provider-ab.py etc.), which must
# pull from the provider itself even when Threadfin's copy goes through the cushion.
DIRECT_OUTPUT = "/srv/docker/threadfin/conf/live_only_direct.m3u"
# Delay-cushion trial (#87, 2026-11-28): when set (e.g. http://192.168.0.21:34410), Threadfin's
# playlist points Plex at scripts/livetv-cushion.py, which holds ~15 s of video and feeds Plex at
# playback speed, so the provider's routine 8-14 s silences never reach Plex. Empty = Plex goes
# straight to the provider (the pre-trial setup). Set in .env, then rerun this script and restart Threadfin.
CUSHION_BASE = os.environ.get("CUSHION_BASE", "").rstrip("/")
# Optional first-test limit: comma-separated tvg-ids that go through the cushion; empty = all channels.
CUSHION_ONLY = {x.strip().lower() for x in os.environ.get("CUSHION_ONLY", "").split(",") if x.strip()}

# Refuse to publish a lineup smaller than this. The provider can answer 200 OK with an
# empty or truncated stream list (expired auth, upstream hiccup); without this floor the
# nightly cron would happily overwrite a working 361-channel M3U with a header and nothing
# else. Current lineup is ~361, so 100 is a wide margin that still catches a wipe.
MIN_CHANNELS = 100

# Override broken/missing provider logos with stable ones (matched by name substring,
# case-insensitive). The provider's EPG lists a dead Bing search-thumbnail as CBS's
# primary icon (Threadfin picks the first <icon>, which 404s). Point it at the
# provider's OWN logo CDN (185.193.88.130) instead — same source Threadfin already
# caches successfully for every other channel. Requires x-update-channel-icon=True on
# the channel in xepg.json so Threadfin uses this M3U logo over the EPG icon.
LOGO_OVERRIDES = {
    "CBS 2 WFMY GREENSBORO": "http://185.193.88.130:80/images/d90cbfe9c7b343dd2eafef8117272284.png",
    # CBS 6 WKMG ORLANDO: every logo the provider offers for this channel is dead —
    # its own tvg-logo/EPG icon (Bing thumbnail, 404s) AND the "mega-list" duplicate
    # entry's icon (23.227.147.172 returns HTTP 200 but the body is a Swift object-
    # storage "File not found" error page, not an image — check content, not just
    # status). Using the real station logo from Wikimedia Commons instead, which is
    # in fact the exact file the provider's dead link was trying to mirror (its
    # error body literally names ".../WKMG-TV_Logo.jpg").
    "CBS 6 WKMG ORLANDO": "https://upload.wikimedia.org/wikipedia/commons/d/d7/WKMG-TV_Logo.jpg",
    # NBC 2 WESH ORLANDO: same story — its own tvg-logo (23.227.147.172) is also a
    # broken-storage error page, not an image. The provider's "mega-list" duplicate
    # entry (USA NBC Orlando WESH, stream 648655) has a genuinely live logo on the
    # same host, confirmed by fetching and viewing it directly.
    #
    # DO NOT point this at the provider's URL directly (tried both http and https,
    # same result): Threadfin's own image-cache rewrite has a URL-construction bug
    # that fires whenever it successfully downloads and caches a source image —
    # it emits a malformed "/images//home/threadfin/conf/cache/images/<hash>.png"
    # path (real leading absolute path baked into the URL) that 301-redirects
    # instead of serving the picture, rendering as a blank/transparent tile in
    # Plex rather than a broken-image icon. CBS's Wikimedia URL above only
    # "works" because Threadfin's minimal image apparently can't complete a TLS
    # fetch to a cert-validated host and silently falls back to passing the raw
    # URL through uncached — an accidental workaround, not a real fix.
    # The real fix: point tvg-logo at the file Threadfin ALREADY cached correctly
    # on disk (confirmed valid 267x154 PNG at
    # cache/images/5754cc8a4a5e72bb7cc79d3c0585559b.png) via its OWN clean
    # /images/<hash> URL, bypassing the buggy rewrite path entirely since the
    # source is already local. Confirmed 2026-09-02.
    "NBC 2 WESH ORLANDO": "http://192.168.0.21:34400/images/5754cc8a4a5e72bb7cc79d3c0585559b.png",
}

# Override a missing epg_channel_id (matched by name substring, case-insensitive).
# The provider gives this channel no epg_channel_id at all, which writes a literal
# tvg-id="None" into the M3U. Threadfin then treats it as an unmapped/inactive
# channel and silently backs its "url" field with a shared placeholder stream (a
# dead-channel filler loop, not real content) EVERY time it re-ingests the
# playlist — a direct xepg.json "url" edit gets clobbered on the next restart, so
# the fix has to happen here, upstream of Threadfin, not in xepg.json.
# nbcwesh.us is the real guide id for this affiliate group, borrowed from the
# WESH Daytona Beach duplicate feed which does carry it (confirmed real programme
# data). Broke live playback for ~30min on 2026-09-02 before this was found.
EPG_ID_OVERRIDES = {
    "NBC 2 WESH ORLANDO": "nbcwesh.us",
}

# Groups included entirely — no name filtering applied
FULL_GROUPS = {
    "USA Latin UNIVISION",
    "USA Latin TELEMUNDO",
    "USA Latin GALAVISION",
    "USA Latin UNIMAS",
    "MX: Mexico Entertainment",
    "MX: Mexico General",
    "MX: Mexico News",
    "MX: Mexico Kids",
    "MX: Mexico Sports",
}

# Groups included only if channel name matches one of the listed keywords (case-insensitive)
CURATED_GROUPS = {
    "USA Sports": [
        "ESPN HD", "ESPN 2", "ESPN NEWS HD", "ESPN U HD", "ESPN SEC Network",
        "FOX SPORTS 1 HD", "FOX SPORTS 2 HD", "CBS Sports Network",
        "NFL Redzone", "Golf LHD", "Tennis Channel",
        "ACC Network", "Big Ten Network UHD", "PAC-12 Mountain",
        "UFC Fight Pass", "Fight Network", "MavTV Motorsports",
        "Olympic Channel", "Stadium 1", "FS1", "FS2",
        "NHL NETWORK HD", "CBS Sports Golazo",
        "FOX DEPORTES HD",
        "NFL NETWORK (Backup)",
    ],
    "USA NBC Sports": [
        "NBC GOLF HD",
    ],
    "USA News": [
        "CNN UHD", "CNN INTERNATIONAL", "CNN*", "Fox News Channel",
        "Fox Business UHD", "CNBC UHD", "C-SPAN", "C-SPAN 2", "C-SPAN 3",
        "AL JAZEERA HD", "NewsNation", "NEWSMAX", "Newsmax 2",
        "OAN (One America News Network)", "BBC World News",
        "Bloomberg", "HLN", "FOX Weather", "Scripps News",
    ],
    "USA Entertainment": [
        "AMC", "A&E UHD", "Animal Planet East UHD", "BET East", "BET HER",
        "Bravo East", "Comedy Central FHD", "Discovery East", "Discovery Family",
        "E! Entertainment", "Food Network East UHD", "Freeform",
        "FX", "GSN (Game Show Network)", "Hallmark Channel",
        "Hallmark Movies & Mysteries UHD", "HGTV East UHD", "History East UHD",
        "IFC", "Lifetime East UHD", "MTV East UHD", "Nat Geo East",
        "Syfy East", "TBS East", "TLC East", "TNT East FHD",
        "truTV East", "USA Network East", "VH1 UHD",
        "BBC America HD", "The Weather Channel", "Oxygen East",
        "Paramount East UHD", "Science Channel",
    ],
    "USA Movies Channels": [
        "HBO East", "HBO Comedy", "HBO Drama", "HBO Hits East", "HBO West",
        "Showtime Showcase", "Showtime Extreme", "Showtime 2",
        "Cinemax East", "Cinemax Hits East",
        "StarZ East", "Starz Cinema", "Starz Encore East", "Starz in Black East",
        "TCM", "Turner Classic Movies", "FXM", "FX East UHD",
        "EPIX", "EPIX2", "The Film Detective", "RetroPlex East",
        "Sundance", "MGM+ UHD", "LIFETIME MOVIES HD",
    ],
    # Broadcast locals — one reliable affiliate per network, plus Orlando locals
    "USA Local - FOX": [
        "FOX 5 WNYW NEW YORK",
        "FOX 35 WOFL ORLANDO",
    ],
    "USA Local - ABC": [
        "ABC 7 WABC NEW YORK",
        "ABC 9 WFTV ORLANDO",
    ],
    "USA Local - CBS": [
        "CBS 2 WFMY GREENSBORO",
        "CBS 6 WKMG ORLANDO",
    ],
    "USA Local - NBC": [
        "NBC 2 WESH ORLANDO",
    ],
    "USA Family & Kids": [
        "Cartoon Network East", "Disney Channel East", "Disney Junior East",
        "Disney XD", "Nick Jr East", "Nickelodeon UHD",
        "Boomerang", "PBS Kids", "Teen Nick", "Nick Toon UHD",
    ],
}

# Exact channel names (case-sensitive) for groups where a substring keyword would also
# pull in unwanted siblings (e.g. "USA NFL Network" would also match the "... SD" feed)
EXACT_NAMES = {
    "USA NFL - Sunday Ticket": {"USA NFL Network"},
}

def fetch(action):
    url = f"{HOST}/player_api.php?username={USERNAME}&password={PASSWORD}&action={action}"
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)

def matches_curated(name, keywords):
    name_lower = name.lower().rstrip("*").strip()
    for kw in keywords:
        if kw.lower().rstrip("*").strip() in name_lower:
            return True
    return False

print("Fetching live categories...")
categories = fetch("get_live_categories")
cat_map = {c["category_id"]: c["category_name"] for c in categories}
print(f"  {len(categories)} categories")

print("Fetching live streams...")
streams = fetch("get_live_streams")
print(f"  {len(streams)} total live streams")

kept = 0
skipped = 0

print(f"Writing curated M3U to {OUTPUT}...")
tmp_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(OUTPUT), suffix=".m3u.tmp")
dtmp_fd, dtmp_path = tempfile.mkstemp(dir=os.path.dirname(OUTPUT), suffix=".m3u.tmp")
with os.fdopen(tmp_fd, "w", encoding="utf-8") as f, os.fdopen(dtmp_fd, "w", encoding="utf-8") as d:
    f.write("#EXTM3U\n")
    d.write("#EXTM3U\n")
    for s in streams:
        name = s.get("name", "")
        stream_id = s.get("stream_id", "")
        logo = s.get("stream_icon", "")
        for ov_key, ov_url in LOGO_OVERRIDES.items():
            if ov_key.lower() in name.lower():
                logo = ov_url
                break
        epg_id = s.get("epg_channel_id", "")
        if not epg_id:
            for ov_key, ov_id in EPG_ID_OVERRIDES.items():
                if ov_key.lower() in name.lower():
                    epg_id = ov_id
                    break
        cat_id = str(s.get("category_id", ""))
        group = cat_map.get(cat_id, "Uncategorized")

        include = False
        if group in FULL_GROUPS:
            include = True
        elif group in CURATED_GROUPS:
            include = matches_curated(name, CURATED_GROUPS[group])
        elif name in EXACT_NAMES.get(group, ()):
            include = True

        if include:
            direct = f"{HOST}/{USERNAME}/{PASSWORD}/{stream_id}.ts"
            cushioned = CUSHION_BASE and (not CUSHION_ONLY or (epg_id or "").lower() in CUSHION_ONLY)
            url = f"{CUSHION_BASE}/x/{stream_id}.ts" if cushioned else direct
            extinf = f'#EXTINF:-1 tvg-id="{epg_id}" tvg-name="{name}" tvg-logo="{logo}" group-title="{group}",{name}\n'
            f.write(f"{extinf}{url}\n")
            d.write(f"{extinf}{direct}\n")
            kept += 1
        else:
            skipped += 1

if kept < MIN_CHANNELS:
    os.unlink(tmp_path)
    os.unlink(dtmp_path)
    raise SystemExit(
        f"ABORT: only {kept} channels matched (minimum {MIN_CHANNELS}). "
        f"Existing {OUTPUT} left untouched."
    )

os.chmod(tmp_path, 0o664)
os.chmod(dtmp_path, 0o664)
os.replace(dtmp_path, DIRECT_OUTPUT)
os.replace(tmp_path, OUTPUT)

print(f"Done. {kept} channels kept, {skipped} skipped. Cushion: {CUSHION_BASE or 'off (direct)'}.")
