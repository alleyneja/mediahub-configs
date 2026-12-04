#!/usr/bin/env python3
"""Why does Seerr show owned titles as requested/partial? Run on production: python3 -I scripts/seerr_availability_audit.py
Classifies every non-available Seerr request against Radarr/Sonarr (and, through Seerr's plex
ratingKey, Plex). Categories and the Dec 2026 findings: memory gotcha_seerr_availability_blockers /
the commit that added this file. Read-only.
"""
# Classify every Seerr request that isn't "available": what Seerr thinks vs Sonarr/Radarr vs Plex.
import json, re, urllib.request, collections
def get(url, hdr):
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60))
key = lambda p: re.search(r'<ApiKey>([^<]+)', open(p).read()).group(1)
SK = {'X-Api-Key': json.load(open('/srv/docker/seer/settings.json'))['main']['apiKey']}
RA = {'X-Api-Key': key('/srv/docker/radarr/config.xml')}; SO = {'X-Api-Key': key('/srv/docker/sonarr/config.xml')}
ST = {1:'unknown',2:'pending',3:'processing',4:'partial',5:'available',6:'blacklisted',7:'deleted'}
reqs, skip = [], 0
while True:
    d = get(f'http://127.0.0.1:5055/api/v1/request?take=100&skip={skip}&filter=all', SK)
    reqs += d['results']; skip += 100
    if skip >= d['pageInfo']['results']: break
radarr = {m['tmdbId']: m for m in get('http://127.0.0.1:7878/api/v3/movie', RA)}
sonarr = {s['tvdbId']: s for s in get('http://127.0.0.1:8989/api/v3/series', SO)}
seen, out = set(), collections.defaultdict(list)
for q in reqs:
    m = q['media']
    if ST.get(m['status']) in ('available', 'deleted') or m['id'] in seen: continue
    seen.add(m['id'])
    if m['mediaType'] == 'movie':
        try: title = get(f"http://127.0.0.1:5055/api/v1/movie/{m['tmdbId']}", SK)['title']
        except Exception: title = '?'
        r = radarr.get(m['tmdbId'])
        if not r: cat = 'MOVIE: not in Radarr'
        elif r.get('hasFile'): cat = 'MOVIE: Radarr HAS file, Seerr not marked (Plex link missing)' if not m.get('ratingKey') else 'MOVIE: Radarr has file AND Plex linked'
        else: cat = 'MOVIE: Radarr has NO file (never downloaded)'
        out[cat].append(f"{title} (tmdb {m['tmdbId']}, {ST[m['status']]}, plexKey={m.get('ratingKey')}, req {q['createdAt'][:10]})")
    else:
        t = get(f"http://127.0.0.1:5055/api/v1/tv/{m['tmdbId']}", SK)
        tm = {s['seasonNumber']: s['episodeCount'] for s in t.get('seasons', []) if s['seasonNumber'] > 0}
        s = sonarr.get(m['tvdbId'])
        so = {x['seasonNumber']: x.get('statistics', {}) for x in (s or {}).get('seasons', []) if x['seasonNumber'] > 0}
        seerr_seasons = {x['seasonNumber']: ST.get(x['status']) for x in (t.get('mediaInfo') or {}).get('seasons', [])}
        req_seasons = sorted({x['seasonNumber'] for qq in (t.get('mediaInfo') or {}).get('requests', []) for x in qq.get('seasons', [])})
        bad = [n for n in req_seasons if n > 0 and seerr_seasons.get(n) != 'available']
        detail = []
        for n in sorted(bad):
            ss = so.get(n)
            detail.append(f"S{n}: tmdb {tm.get(n)} eps / sonarr {'—' if ss is None else str(ss.get('episodeFileCount'))+'/'+str(ss.get('episodeCount'))+' aired'}")
        if not s: cat = 'TV: not in Sonarr'
        elif any(so.get(n) is None for n in bad): cat = 'TV: season exists on TMDB but NOT in Sonarr/TVDB (numbering mismatch)'
        elif not bad: cat = 'TV: every requested season is available (other seasons not requested)'
        elif all(so[n].get('episodeFileCount', 0) >= so[n].get('episodeCount', 1) for n in bad): cat = 'TV: Sonarr has every episode of the flagged seasons, Seerr not marked'
        else: cat = 'TV: Sonarr is genuinely missing episodes'
        tot_tm, tot_so = sum(tm.values()), sum(x.get('totalEpisodeCount', 0) for x in so.values())
        out[cat].append(f"{t.get('name')} (tvdb {m['tvdbId']}, tmdb {len(tm)}s/{tot_tm}ep vs sonarr {len(so)}s/{tot_so}ep) :: " + '; '.join(detail[:6]) + (' ...' if len(detail) > 6 else ''))
for cat in sorted(out):
    print(f'\n## {cat}  [{len(out[cat])}]')
    for line in out[cat]: print('  -', line[:220])
