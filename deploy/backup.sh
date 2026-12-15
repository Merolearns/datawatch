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
# Job status and failure alert (track EA): every run records
# last_run_at and last_result (ok or failed, with the failing
# stage) in the status JSON at DATAWATCH_BACKUP_STATUS_PATH
# (default /srv/datawatch/backup-status.json), merging with the
# last_local_at / last_offhost_at fields the backup scripts
# maintain. When DATAWATCH_BACKUP_ALERT_WEBHOOK_URL is set in
# backup.env, a failure also POSTs one plain JSON alert (job,
# stage, time; never secrets, paths beyond the snapshot name, or
# the passphrase). Template: deploy/backup-job.example.
# Runbook: docs/backup-job.md.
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

STAGE="start"

# Merge job fields into the status JSON without dropping the
# snapshot fields other scripts maintain. Values are fixed
# strings and timestamps only, never secrets.
write_status() {
  python3 - "${DATAWATCH_BACKUP_STATUS_PATH:-/srv/datawatch/backup-status.json}" "$1" "$STAGE" <<'PYEOF' || true
import json, os, sys, datetime
path, result, stage = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        data = {}
except (OSError, ValueError):
    data = {}
data["last_run_at"] = datetime.datetime.now(
    datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
data["last_result"] = result
if result == "failed":
    data["last_error_stage"] = stage
else:
    data.pop("last_error_stage", None)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(data, fh)
os.replace(tmp, path)
PYEOF
}

alert_failure() {
  if [ -n "${DATAWATCH_BACKUP_ALERT_WEBHOOK_URL:-}" ]; then
    curl -fsS --proto '=https' --max-redirs 0 --connect-timeout 5 --max-time 15 -X POST \
      -H 'Content-Type: application/json' \
      --data "{\"job\":\"datawatch-backup\",\"result\":\"failed\",\"stage\":\"$STAGE\",\"at\":\"$(date -u +%FT%TZ)\"}" \
      "$DATAWATCH_BACKUP_ALERT_WEBHOOK_URL" >/dev/null 2>&1 || \
      log "WARNING: backup failure alert webhook did not deliver"
  fi
}

on_exit() {
  code=$?
  trap - EXIT
  if [ "$code" -ne 0 ]; then
    log "ERROR: backup failed at stage $STAGE (exit $code)"
    write_status failed
    alert_failure
  fi
  exit "$code"
}
trap on_exit EXIT

mkdir -p "$BACKUP_DIR"

# Optional owner-approved off-host hook configuration. Kept separate
# from /srv/datawatch/.env so this script never reads app secrets.
if [ -f /srv/datawatch/backup.env ]; then
  set -a
  # shellcheck disable=SC1091
  . /srv/datawatch/backup.env
  set +a
fi

STAGE="container-check"
docker ps --format '{{.Names}}' | grep -qx 'datawatch' || {
  log "ERROR: datawatch container is not running; nothing to back up"
  exit 1
}

# Snapshot via the sqlite3 backup API inside the running container
# (handles a concurrently-writing scheduler thread), then copy it out.
STAGE="snapshot"
docker exec datawatch python3 -c \
  "import sqlite3; src = sqlite3.connect('/data/datawatch.db'); dst = sqlite3.connect('/tmp/dw-backup.db'); src.backup(dst); dst.close(); src.close()"
docker cp datawatch:/tmp/dw-backup.db "$SNAPSHOT"
docker exec datawatch rm -f /tmp/dw-backup.db

# Finalize checkpoints the WAL copy into one self-contained file and
# verifies integrity and foreign keys before rotation or off-host copy.
STAGE="finalize"
python3 "$BACKUP_PY" finalize --snapshot "$SNAPSHOT"
log "backup ok: $SNAPSHOT"

# Off-host copy last: a hook failure must not lose the local snapshot,
# but it must fail the run so the gap is visible in the log.
STAGE="offhost"
python3 "$BACKUP_PY" offhost --snapshot "$SNAPSHOT"
# Rotate only after the off-host step succeeds, so a failed
# push never prunes the previous verified local backups.
STAGE="rotate"
python3 "$BACKUP_PY" rotate --dir "$BACKUP_DIR" --keep "$KEEP"
STAGE="done"
write_status ok
log "backup job ok"
