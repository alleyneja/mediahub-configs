#!/usr/bin/env python3
"""Fix a wrong Plex match so its Guids carry the expected TMDB/TVDB id (Seerr links ONLY via those).
Run on r9 (reads the Plex token from Preferences.xml). Prefer an exact-id search title:
  python3 -I plex_fixmatch.py 111709 "tmdb://1008042" "tmdb-1008042"
Title searches can return several same-named films (4x "Talk to Me" 2023) and the loop then
tries wrong ones first. Merged shows (two folders, one item) need PUT /library/metadata/<key>/split first.
"""
# Re-match Plex items until their Guids contain the expected id. Run ON r9 with python3 -I.
#   plex_fixmatch.py <ratingKey> <expected guid e.g. tmdb://2118|tvdb://71278> <search title> [year]
# Search title may be an exact id, e.g. tmdb-1008042 / tvdb-71278 / tt0119488 (one exact candidate).
import json, re, sys, time, urllib.parse, urllib.request
P = 'http://127.0.0.1:32400'
T = re.search(r'PlexOnlineToken="([^"]+)"', open('/srv/docker/plex/Library/Application Support/Plex Media Server/Preferences.xml').read()).group(1)
def call(path, method='GET', **q):
    q['X-Plex-Token'] = T
    r = urllib.request.Request(f'{P}{path}?{urllib.parse.urlencode(q)}', method=method, headers={'Accept': 'application/json'})
    b = urllib.request.urlopen(r, timeout=60).read()
    return json.loads(b) if b.strip().startswith(b'{') else None
def guids(k):
    m = call(f'/library/metadata/{k}')['MediaContainer']['Metadata'][0]
    return m['title'], m.get('year'), [g['id'] for g in m.get('Guid', [])]
key, want, title = sys.argv[1], set(sys.argv[2].split('|')), sys.argv[3]
year = sys.argv[4] if len(sys.argv) > 4 else ''
print('before:', guids(key))
if want & set(guids(key)[2]):
    print('already correct'); sys.exit(0)
q = {'manual': 1, 'title': title}
if year: q['year'] = year
cands = (call(f'/library/metadata/{key}/matches', **q) or {}).get('MediaContainer', {}).get('SearchResult', [])
for c in cands[:6]:
    kw = {'guid': c['guid'], 'name': c['name']}
    if c.get('year'): kw['year'] = c['year']
    try:
        call(f'/library/metadata/{key}/match', 'PUT', **kw)
    except Exception as e:
        print('  match call failed for', c['name'], e); continue
    for _ in range(10):
        time.sleep(2)
        t, y, g = guids(key)
        if g: break
    print(f'  tried {c["name"]} ({c.get("year")}) -> {g}')
    if want & set(g):
        print('FIXED:', t, y, g); sys.exit(0)
print('NOT FIXED - candidates were:', [(c['name'], c.get('year')) for c in cands[:6]]); sys.exit(1)
