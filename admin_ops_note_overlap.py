"""Admin ops note overlap section (track MW).

Extracted from admin_ops_note_sections: _overlap_lines builds the
webhook signing rotation overlap lines for the operator note
(active and expired overlap counts, purge visibility, and the
stuck-scheduler and interrupted-run warnings). Counts, ages, and
times only, never secret values. admin_ops_note_sections
re-exports it, so the rendered note is unchanged.
admin_ops_note_overlap is canonical: patch _overlap_lines here,
not through admin_ops_note_sections. The purge visibility
lines and the age wording moved to admin_ops_note_purge
(track SL) and are re-exported here; their bodies live there.
"""

import store

from admin_ops_note_purge import (  # noqa: F401  (re-exported; patch admin_ops_note_purge)
    _age_text,
    _purge_lines,
)


def _overlap_lines(db_path):
    lines = []
    # Signing overlap counts (track DF): expired
    # previous secrets stop signing at their
    # scheduled end; the daily purge removes them
    # from the live database. Counts only. Purge
    # visibility (track DJ): last run, oldest
    # expired age, and a stuck-scheduler warning,
    # so a quiet purge and a dead scheduler no
    # longer look the same.
    overlap = store.signing_overlap_purge_status(
        db_path)

    if overlap is None:
        lines.append(
            "Webhook signing rotation overlaps: "
            "counts unavailable; the signing "
            "table is missing, which needs "
            "operator attention.")
    else:
        lines.append(
            "Webhook signing rotation overlaps: "
            + str(overlap["active"])
            + " active, "
            + str(overlap["expired_pending"])
            + " expired awaiting the daily purge"
            + (" (oldest expired "
               + _age_text(overlap[
                   "oldest_expired_age_seconds"])
               + " ago, at "
               + overlap["oldest_expired_until"][:16]
               .replace("T", " ")
               + " UTC)"
               if overlap["expired_pending"]
               else "")
            + ". Signing with a previous secret "
            "stops at its scheduled end; the "
            "purge only clears the stored copy "
            "from live records afterwards, "
            "within about a day. Backups taken "
            "before removal still hold them, "
            "encrypted, until those backups "
            "rotate out. Each expiry is recorded "
            "in the audit log as "
            "webhook_signing_overlap_expired, "
            "naming the dataset, so one "
            "dataset's expiry can be checked "
            "there (the audit log is in the "
            "account export)."
            + ("" if (overlap["stuck"]
                      or overlap["heartbeat_stale"]
                      or overlap["no_expiry"]
                      or overlap["interrupted"]
                      or overlap["in_progress"])
               else " No action needed."))
        lines.extend(_purge_lines(overlap))
    return lines
