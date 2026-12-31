#!/bin/bash
# Authentik DB backup. media/ and certs/ directories on this instance are
# empty (checked 2026-09-06); blueprints are already git-tracked in
# mediahub-configs. The only real state living outside those is this
# database -- users, groups, providers, flows, policies, tokens.
set -euo pipefail

BACKUP_DIR=/srv/docker/authentik/backups
KEEP_DAYS=14
STAMP=$(date +%Y%m%d-%H%M%S)

mkdir -p "$BACKUP_DIR"

docker exec -t authentik-postgres pg_dump --clean --if-exists \
  --dbname=authentik --username=authentik \
  | gzip --rsyncable > "$BACKUP_DIR/authentik-db-$STAMP.sql.gz"

find "$BACKUP_DIR" -name "authentik-db-*.sql.gz" -mtime "+$KEEP_DAYS" -delete
