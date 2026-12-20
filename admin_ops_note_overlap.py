"""Admin ops note overlap section (track MW).

Extracted from admin_ops_note_sections: _overlap_lines builds the
webhook signing rotation overlap lines for the operator note
(active and expired overlap counts, purge visibility, and the
stuck-scheduler and interrupted-run warnings). Counts, ages, and
times only, never secret values. admin_ops_note_sections
re-exports it, so the rendered note is unchanged.
admin_ops_note_overlap is canonical: patch _overlap_lines here,
not through admin_ops_note_sections.
"""

import store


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

    def _age_text(seconds):
        if seconds < 3600:
            value = max(1, seconds // 60)
            unit = "minute"
        elif seconds < 86400:
            value = seconds // 3600
            unit = "hour"
        else:
            value = seconds // 86400
            unit = "day"
        return (str(value) + " " + unit
                + ("" if value == 1 else "s"))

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
        lines.append(
            "Webhook signing overlap purge: "
            + ("last completed "
               + overlap["last_purge_at"][:16]
               .replace("T", " ")
               + " UTC and removed "
               + str(overlap["last_purge_count"])
               + " expired secret"
               + ("" if overlap["last_purge_count"]
                  == 1 else "s") + "."
               if overlap["last_purge_at"] else
               "no run recorded yet; the daily "
               "purge records its time and count "
               "here after it first runs."))
        if overlap["in_progress"]:
            lines.append(
                "Webhook signing overlap purge: "
                "a run started "
                + overlap["run_started_at"][:16]
                .replace("T", " ")
                + " UTC is in progress and has "
                "removed "
                + str(overlap["run_purged"])
                + " expired secret"
                + ("" if overlap["run_purged"]
                   == 1 else "s")
                + " in "
                + str(overlap["run_batches"])
                + " batch"
                + ("" if overlap["run_batches"]
                   == 1 else "es")
                + " so far.")
        if overlap["interrupted"]:
            lines.append(
                "Warning: a webhook signing "
                "overlap purge started "
                + overlap["run_started_at"][:16]
                .replace("T", " ")
                + " UTC, removed "
                + str(overlap["run_purged"])
                + " expired secret"
                + ("" if overlap["run_purged"]
                   == 1 else "s")
                + " in "
                + str(overlap["run_batches"])
                + " batch"
                + ("" if overlap["run_batches"]
                   == 1 else "es")
                + ", and did not finish, so that "
                "run was interrupted. Signing "
                "already stopped at each "
                "scheduled end and current "
                "signing with the active secret "
                "is unaffected; only removal of "
                "the stored copies is delayed. "
                + ("Automatic hourly retries "
                   "are used up ("
                   + str(overlap["run_retries"])
                   + " of "
                   + str(overlap["max_retries"])
                   + "); check the app log for "
                   "signing_overlap_purge_error, "
                   "fix the cause, and restart "
                   "the app to resume, or wait "
                   "for the next daily purge."
                   if overlap[
                       "retries_exhausted"]
                   else "It will retry "
                   "automatically within the "
                   "hour ("
                   + str(overlap["run_retries"])
                   + " of "
                   + str(overlap["max_retries"])
                   + " hourly retries used); no "
                   "manual action is needed "
                   "unless this warning is still "
                   "here once the retries are "
                   "used up, in which case check "
                   "the app log "
                   "for "
                   "signing_overlap_purge_error."))
        elif overlap["stuck"]:
            lines.append(
                "Warning: expired signing "
                "secrets are waiting and the "
                "daily purge "
                + ("has no recorded run; if this "
                   "deployment is more than 36 "
                   "hours old, the scheduler may "
                   "be stuck"
                   if not overlap["last_purge_at"]
                   else "last completed "
                   + _age_text(overlap[
                       "last_purge_age_seconds"])
                   + " ago"
                   + (" but left an older expired "
                      "secret behind, so the purge "
                      "itself may be failing"
                      if overlap["missed_by_purge"]
                      else ", over the 36-hour "
                      "limit, so the scheduler "
                      "may be stuck"))
                + ". Signing already stopped "
                "at each scheduled end; only "
                "removal of the stored copies is "
                "delayed. Check that the app "
                "process and its scheduler are "
                "running, and look for "
                "signing_overlap_purge_error in "
                "the app log.")
        elif overlap["heartbeat_stale"]:
            lines.append(
                "Warning: the daily signing "
                "overlap purge "
                + ("recorded a time that does "
                   "not parse or is in the "
                   "future, which needs operator "
                   "attention."
                   if overlap["degraded_time"]
                   else "last completed "
                   + _age_text(overlap[
                       "last_purge_age_seconds"])
                   + " ago, over the 36-hour "
                   "limit, so the scheduler may "
                   "be stuck even though no "
                   "expired secrets are waiting "
                   "yet. Check that the app "
                   "process and its scheduler are "
                   "running."))
        if overlap["no_expiry"]:
            lines.append(
                "Warning: "
                + str(overlap["no_expiry"])
                + " previous signing secret"
                + ("" if overlap["no_expiry"] == 1
                   else "s")
                + " stored with no overlap end "
                "time, so the daily purge cannot "
                "expire "
                + ("it" if overlap["no_expiry"] == 1
                   else "them")
                + ". Rotate or revoke signing "
                "on the affected dataset to "
                "clear the stored copy.")
    return lines
