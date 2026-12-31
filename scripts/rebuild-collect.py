#!/usr/bin/env python3
"""Gather what a rebuild of i7, r9 and x51 needs and that no other backup holds (mediahub-issues #103).

    rebuild-collect.py                 on i7: write ~/rebuild-staging/<host>.tar for every host
    sudo rebuild-collect.py --emit H   on host H: write that host's tar to stdout

offsite-backup.sh runs this first, then restic encrypts the staging folder to Google Drive.
The tars hold passwords and keys in plain text, so the folder is mode 700 and never goes in git.

Databases are never copied raw: SQLite goes through the online backup API, Postgres and MariaDB are
dumped, and apps that make their own backups contribute their newest one. Two exceptions are live
file copies: CouchDB (append-only files) and the Minecraft servers (a world being written during the
copy may be slightly inconsistent).

A missing item or a failed dump is reported and gives a non-zero exit; the rest is still collected.
An unreachable host keeps its previous tar.
"""
import glob
import io
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile

STAGING = "/home/jay/rebuild-staging"
HOME = "/home/jay"
REPO = HOME + "/mediahub-configs"
D = "/srv/docker"
SSH = {  # host -> ssh arguments; i7 runs locally
    "r9": ["-o", "HostKeyAlias=192.168.0.149", "jay@192.168.0.22"],
    "x51": ["jay@192.168.0.20"],
}
SKIP_DIRS = {"cache", "Cache", "caches", "logs", "Logs", "__pycache__", "node_modules"}

# Every entry is a glob. A pattern that matches nothing is a warning only in "need".
COMMON = [
    "/etc/fstab", "/etc/docker/daemon.json", "/etc/default/tailscaled", "/etc/netplan",
    "/etc/systemd/system/*.service", "/etc/systemd/system/*.timer", "/etc/systemd/system/*.d",
    "/etc/sudoers.d", "/etc/ufw/*.rules", "/etc/cron.d", "/etc/apt/sources.list.d",
    "/var/spool/cron/crontabs",
    REPO + "/scripts/*.env", REPO + "/scripts/*.password", REPO + "/stacks/*/.env", REPO + "/stacks/*/*.env",
]

HOSTS = {
    "i7": {
        "need": [
            HOME + "/.router.env", HOME + "/.config/rclone/rclone.conf",
            D + "/adguardhome/conf", D + "/threadfin/conf/*.json", "/var/www/pterodactyl/.env", "/etc/pterodactyl",
        ],
        "extra": [
            HOME + "/*.sh", D + "/*/discord.env", D + "/caddy/Caddyfile",
            D + "/sabnzbd/sabnzbd.ini", D + "/qbittorrent/qBittorrent", D + "/seer/settings.json",
            D + "/opengym/data", D + "/couchdb", D + "/homepage/config", D + "/kavita/config/appsettings.json",
            D + "/suwayomi/data/server.conf", D + "/calibre-web/config/*.json", D + "/calibre-web/config/.key",
            "/var/lib/docker/volumes/discovery-bot_discovery-bot-data/_data",
        ],
        # newest file in each folder matching the pattern
        "newest": [
            D + "/sonarr/Backups/**/*.zip", D + "/radarr/Backups/**/*.zip", D + "/lidarr/Backups/**/*.zip",
            D + "/prowlarr/Backups/**/*.zip", D + "/bazarr/backup/**/*.zip",
            D + "/bookshelf/ebooks/config/Backups/**/*.zip", D + "/bookshelf/audiobooks/config/Backups/**/*.zip",
            D + "/threadfin/conf/backup/*.zip", D + "/kavita/config/backups/*.zip",
            D + "/suwayomi/data/backups/*.tachibk", D + "/calibre-web/backups/metadata-*.db.gz",
        ],
        "sqlite": [
            D + "/visibility/uptime-kuma/kuma.db", D + "/aurral/data/aurral.db", D + "/seer/db/db.sqlite3",
            D + "/sabnzbd/admin/history1.db", D + "/calibre-web/config/app.db", D + "/calibre-web/config/cwa.db",
        ],
        "commands": {
            "dumps/pterodactyl-panel.sql": ["mysqldump", "--single-transaction", "--routines", "panel"],
            "dumps/mealie.sql": ["docker", "exec", "mealie-postgres", "sh", "-c", 'pg_dumpall -U "$POSTGRES_USER"'],
        },
    },
    "r9": {
        "need": ["/etc/pterodactyl", "/srv/pterodactyl"],
        "extra": [
            HOME + "/*.sh", D + "/caddy-r9", D + "/wardrowbe/uploads", HOME + "/.config/sunshine", HOME + "/ES-DE/settings",
            HOME + "/ES-DE/custom_systems", HOME + "/ES-DE/gamelists", HOME + "/.config/rpcs3/*.yml",
            HOME + "/.config/retroarch/*.cfg", HOME + "/.config/dolphin-emu", HOME + "/.config/Ryujinx/*.json",
        ],
        "newest": [
            D + "/plex/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db-????-??-??",
            D + "/plex/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.blobs.db-????-??-??",
            D + "/tautulli/backups/tautulli.backup-*.zip", D + "/tautulli/backups/config.backup-*.zip",
        ],
        "sqlite": [],
        "commands": {
            "dumps/wardrowbe.sql": ["docker", "exec", "wardrowbe-postgres", "pg_dumpall", "-U", "wardrobe"],
        },
        "need_file": [D + "/plex/Library/Application Support/Plex Media Server/Preferences.xml"],
    },
    "x51": {
        "need": [],
        "extra": [D + "/homeassistant/config", D + "/mosquitto", "/etc/homelab-drift",
                  "/var/lib/homelab-drift/repo", "/var/lib/homelab-drift/state", "/var/lib/homelab-drift/.ssh"],
        "newest": [], "sqlite": [], "commands": {},
    },
}
INFO = {
    "info/apt-manual.txt": ["apt-mark", "showmanual"],
    "info/containers.txt": ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"],
    "info/ufw-status.txt": ["ufw", "status", "verbose"],
}


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


# Minecraft server programs and libraries are re-downloaded by Pterodactyl's "Reinstall"; worlds,
# plugins, packs and config are kept. Left out to keep the off-site backup within Google Drive.
PTERO_SKIP = {"bedrock_server", "server.jar", "libraries", "versions"}


def keep(info):
    parts = info.name.split("/")
    if parts[:2] == ["srv", "pterodactyl"] and len(parts) == 4 and parts[3] in PTERO_SKIP:
        return None
    if parts[:2] == ["srv", "pterodactyl"] and ".paper-remapped" in parts:
        return None
    if info.isdir() and parts[-1] in SKIP_DIRS:
        return None
    return info if (info.isreg() or info.isdir() or info.issym()) else None


def add_bytes(tar, name, data):
    info = tarfile.TarInfo(name)
    info.size, info.mode = len(data), 0o600
    tar.addfile(info, io.BytesIO(data))


def emit(host):
    spec, problems, seen = HOSTS[host], [], set()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar, tempfile.TemporaryDirectory() as tmp:
        def add(path):
            if path in seen:
                return
            seen.add(path)
            try:
                tar.add(path, arcname=path.lstrip("/"), filter=keep)
            except OSError as e:
                problems.append(f"could not read {path}: {e}")

        for pattern in COMMON + spec["extra"]:
            for path in glob.glob(pattern):
                add(path)
        for pattern in spec["need"] + spec.get("need_file", []):
            found = glob.glob(pattern)
            if not found:
                problems.append(f"nothing matches {pattern}")
            for path in found:
                add(path)
        for pattern in spec["newest"]:
            found = [p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p)]
            if found:
                add(max(found, key=os.path.getmtime))
            else:
                problems.append(f"no backup found for {pattern}")
        for n, path in enumerate(spec["sqlite"]):
            if not os.path.isfile(path):
                problems.append(f"database missing: {path}")
                continue
            copy = os.path.join(tmp, f"{n}.db")
            try:
                src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
                dst = sqlite3.connect(copy)
                src.backup(dst)
                if path.endswith("/uptime-kuma/kuma.db"):
                    # Check history is most of this file and not needed for a rebuild.
                    # This edits the temporary copy only; monitors and settings stay.
                    dst.execute("DELETE FROM heartbeat")
                    dst.commit()
                    dst.execute("VACUUM")
                dst.close()
                src.close()
                tar.add(copy, arcname=path.lstrip("/"))
                os.remove(copy)
            except (sqlite3.Error, OSError) as e:
                problems.append(f"database copy failed: {path}: {e}")
        for name, cmd in {**INFO, **spec["commands"]}.items():
            try:
                out = subprocess.run(cmd, capture_output=True, timeout=600)
            except (OSError, subprocess.TimeoutExpired) as e:
                problems.append(f"{name}: {e}")
                continue
            if out.returncode or not out.stdout:
                problems.append(f"{name}: exit {out.returncode}")
            else:
                add_bytes(tar, name, out.stdout)
    for p in problems:
        warn(f"{host}: {p}")
    return 1 if problems else 0


def collect_flint():
    """Settings backup of the router (GL.iNet Flint 2, mediahub-issues #102). Holds Wi-Fi and admin secrets."""
    cmd = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "HostKeyAlias=192.168.8.1",
           "-i", HOME + "/.ssh/flint2_ed25519", "root@192.168.0.1", "sysupgrade -b -"]
    final = f"{STAGING}/flint.tar.gz"
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        out = None
    if out is not None and out.returncode == 0:
        part = final + ".part"
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(out.stdout)
        if tarfile.is_tarfile(part):
            os.replace(part, final)
            print(f"flint: {os.path.getsize(final) / 1e3:.0f} kB")
            return 0
        os.remove(part)
    warn("flint: settings backup failed; keeping the previous one if there is one")
    return 1


def collect():
    os.makedirs(STAGING, mode=0o700, exist_ok=True)
    os.chmod(STAGING, 0o700)
    script = os.path.abspath(__file__)
    failed = False
    for host in HOSTS:
        if host in SSH:
            cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *SSH[host],
                   f"sudo -n python3 - --emit {host}"]
        else:
            cmd = ["sudo", "-n", "python3", "-", "--emit", host]
        final = f"{STAGING}/{host}.tar"
        part = final + ".part"
        with open(script, "rb") as src, open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            rc = subprocess.run(cmd, stdin=src, stdout=out).returncode
        # 0 = complete, 1 = collected with warnings; anything else = no usable tar
        if rc in (0, 1) and tarfile.is_tarfile(part):
            os.replace(part, final)
            print(f"{host}: {os.path.getsize(final) / 1e6:.0f} MB, exit {rc}")
        else:
            os.remove(part)
            warn(f"{host}: collection failed (exit {rc}); keeping the previous tar if there is one")
        failed = failed or rc != 0
    failed = collect_flint() != 0 or failed
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(emit(sys.argv[2]) if sys.argv[1:2] == ["--emit"] else collect())
