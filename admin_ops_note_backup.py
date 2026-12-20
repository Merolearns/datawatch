"""Admin ops note backup section (track MO).

Extracted from admin_ops_note_sections: _backup_lines builds the
backup status lines for the operator note (last local snapshot,
last encrypted off-host copy, backup job run state) from the
status file the backup scripts maintain. Times and names only,
never secrets. admin_ops_note_sections re-exports it, so the
rendered note is unchanged. admin_ops_note_backup is canonical:
patch _backup_lines here, not through admin_ops_note_sections.
"""

import datetime
import json
import os

import timeutil


def _backup_lines():
    lines = []
    # Backup status (track DQ): last local snapshot
    # and last encrypted off-host push, from the
    # status file the backup scripts maintain.
    # Times and names only, never secrets. A stale
    # or missing off-host copy warns, because a
    # backup that only exists on this host does
    # not survive losing the host.
    backup_status_path = os.environ.get(
        "DATAWATCH_BACKUP_STATUS_PATH", "").strip()
    backup_status = {}
    if backup_status_path:
        try:
            with open(backup_status_path,
                      encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                backup_status = loaded
        except (OSError, ValueError):
            backup_status = {}

    def _backup_age_hours(stamp):
        try:
            parsed = datetime.datetime.strptime(
                stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=datetime.timezone.utc)
        except (TypeError, ValueError):
            return None
        delta = (timeutil.utc_now() - parsed)
        return delta.total_seconds() / 3600

    last_local = backup_status.get("last_local_at")
    last_offhost = backup_status.get("last_offhost_at")
    local_age = _backup_age_hours(last_local)
    offhost_age = _backup_age_hours(last_offhost)
    lines.append(
        "Backups: last local snapshot "
        + (last_local[:16].replace("T", " ")
           + " UTC" if last_local else
           "not recorded")
        + "; last encrypted off-host copy "
        + (last_offhost[:16].replace("T", " ")
           + " UTC" if last_offhost else
           "not recorded")
        + ".")
    if offhost_age is None:
        lines.append(
            "Warning: no encrypted off-host backup "
            "copy is recorded. Backups on this host "
            "only do not survive losing the host; "
            "approve a destination and set the "
            "off-host backup command and passphrase "
            "in the backup environment (see "
            "docs/offhost-backup.md).")
    elif offhost_age > 36:
        lines.append(
            "Warning: the last encrypted off-host "
            "backup copy is over 36 hours old. "
            "Check the backup job and its "
            "destination; local snapshots alone do "
            "not survive losing this host.")
    elif local_age is not None and local_age > 36:
        lines.append(
            "Warning: the last local backup "
            "snapshot is over 36 hours old. Check "
            "the backup job.")
    # Backup job run state (track EA): last run
    # time and result from the same status file.
    last_run = backup_status.get("last_run_at")
    last_result = backup_status.get("last_result")
    if last_run or last_result:
        run_line = (
            "Backup job: last run "
            + (last_run[:16].replace("T", " ")
               + " UTC" if last_run else
               "not recorded")
            + ", result "
            + (last_result if last_result in
               ("ok", "failed") else "not recorded")
            + ".")
        lines.append(run_line)
        run_age = _backup_age_hours(last_run)
        if run_age is not None and run_age > 36:
            lines.append(
                "Warning: the last backup job run "
                "is over 36 hours old. The nightly "
                "job may have stopped; check cron "
                "and the backup log.")
        if last_result == "failed":
            stage = backup_status.get(
                "last_error_stage", "")
            lines.append(
                "Warning: the last backup job run "
                "failed"
                + (" at stage " + stage
                   if stage else "")
                + ". Check the backup log; a "
                "failure alert is sent only when "
                "the alert webhook is configured "
                "(see docs/backup-job.md).")
    else:
        lines.append(
            "Backup job: no run recorded yet. "
            "The nightly job records each run "
            "once wired (see docs/backup-job.md).")
    return lines
