#!/usr/bin/env bash
# DataWatch nightly SQLite snapshot (04:30 UTC, user crontab installed
# by deploy/deploy-remote.sh). Snapshots the database out of the running
# container into /srv/datawatch/backups/, verifies the snapshot
# (integrity and foreign keys), keeps the newest 14 snapshots, and
# fails loudly (nonzero exit, never a silent fake backup).
#
# Off-host copy: create /srv/datawatch/backup.env (mode 600) with
# DATAWATCH_BACKUP_OFFHOST_CMD set to an owner-approved command; the
# snapshot path is appended as the final argument. Until that file
# exists, backups live on this host only and every run logs a warning
# saying so. A failing hook exits nonzero; the local snapshot is kept.
#
# Restore drill: python3 scripts/backup_db.py restore-drill \
#   --snapshot /srv/datawatch/backups/datawatch-<stamp>.db
# proves a snapshot verifies, migrates, and reads back. Only a drilled
# backup is trusted.

set -euo pipefail

BACKUP_DIR="/srv/datawatch/backups"
KEEP=14
STAMP="$(date -u +%Y%m%d-%H%M%S)"
SNAPSHOT="$BACKUP_DIR/datawatch-$STAMP.db"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_PY="$SCRIPT_DIR/../scripts/backup_db.py"

log() { echo "[datawatch-backup $(date -u +%FT%TZ)] $*"; }

mkdir -p "$BACKUP_DIR"

# Optional owner-approved off-host hook configuration. Kept separate
# from /srv/datawatch/.env so this script never reads app secrets.
if [ -f /srv/datawatch/backup.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /srv/datawatch/backup.env
  set +a
fi

docker ps --format '{{.Names}}' | grep -qx 'datawatch' || {
  log "ERROR: datawatch container is not running; nothing to back up"
  exit 1
}

# Snapshot via the sqlite3 backup API inside the running container
# (handles a concurrently-writing scheduler thread), then copy it out.
docker exec datawatch python3 -c \
  "import sqlite3; src = sqlite3.connect('/data/datawatch.db'); dst = sqlite3.connect('/tmp/dw-backup.db'); src.backup(dst); dst.close(); src.close()"
docker cp datawatch:/tmp/dw-backup.db "$SNAPSHOT"
docker exec datawatch rm -f /tmp/dw-backup.db

# Finalize checkpoints the WAL copy into one self-contained file and
# verifies integrity and foreign keys before rotation or off-host copy.
python3 "$BACKUP_PY" finalize --snapshot "$SNAPSHOT"
python3 "$BACKUP_PY" rotate --dir "$BACKUP_DIR" --keep "$KEEP"
log "backup ok: $SNAPSHOT"

# Off-host copy last: a hook failure must not lose the local snapshot,
# but it must fail the run so the gap is visible in the log.
python3 "$BACKUP_PY" offhost --snapshot "$SNAPSHOT"
