#!/usr/bin/env python3
"""plex-end-sessions.py - end every Plex playback session with a message the viewer sees (Plex Pass feature).

Why: maintenance-window.sh's 05:00 "last call" (Dec 2). A Fire TV keeps streaming with the TV off, so an abandoned
overnight stream used to defer reboots week after week. Run on r9 (where Plex runs); production calls it over ssh.
Usage: plex-end-sessions.py [--dry-run] "message shown to viewers"
Prints one line per session: user on player (title): ended | would end | FAILED <why>
"""
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:32400"
PREFS = "/srv/docker/plex/Library/Application Support/Plex Media Server/Preferences.xml"


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    msg = args[0] if args else "Server maintenance: back in a few minutes."
    prefs = subprocess.run(["sudo", "-n", "cat", PREFS], capture_output=True, text=True).stdout
    m = re.search(r'PlexOnlineToken="([^"]+)"', prefs)
    if not m:
        print("FAILED: no Plex token readable")
        return 1
    tok = m.group(1)
    req = urllib.request.Request(f"{BASE}/status/sessions?X-Plex-Token={tok}", headers={"Accept": "application/json"})
    sessions = json.load(urllib.request.urlopen(req, timeout=10))["MediaContainer"].get("Metadata", [])
    rc = 0
    for s in sessions:
        who = f'{s.get("User", {}).get("title", "?")} on {s.get("Player", {}).get("title", "?")} ({s.get("title", "?")})'
        sid = s.get("Session", {}).get("id")
        if not sid:
            print(f"{who}: FAILED no session id")
            rc = 1
            continue
        if dry:
            print(f"{who}: would end (session {sid})")
            continue
        q = urllib.parse.urlencode({"sessionId": sid, "reason": msg, "X-Plex-Token": tok})
        try:
            urllib.request.urlopen(f"{BASE}/status/sessions/terminate?{q}", timeout=10)
            print(f"{who}: ended")
        except Exception as e:  # noqa: BLE001
            print(f"{who}: FAILED {e}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
