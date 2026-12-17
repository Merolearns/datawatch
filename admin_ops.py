"""Admin ops blueprint module (track EJ).

Extracted verbatim from app.py (the /admin/ops route group that lived
inside the measurement hooks closure) with no behavior change: same
URLs, methods, and endpoint names. The only mechanical edits are
app.config -> current_app.config and route decorators replaced by
the explicit register() table at the bottom.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint endpoints
(admin_ops.ops_note) and these routes predate the extraction: their
bare endpoint names (ops_note) are part of the app route map
identity, pinned by tests/test_blueprint_ej.py. The Blueprint object
still names the group; if endpoint renaming ever becomes acceptable,
switch to register_blueprint and update the pins in the same change.
"""

import datetime
import hashlib
import json
import os
import sqlite3
import threading

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    request,
    session,
)
from flask_wtf.csrf import generate_csrf
from markupsafe import escape

import auth
import edge
import jobqueue
import mailer
import monitor
import store
import timeutil

bp = Blueprint("admin_ops", __name__)


def ops_note():
    # Operator note (track BO): which key generations
    # are configured and how old the previous secret
    # is. Key ids and dates only, never secret values.
    user = store.get_user_by_id(
        current_app.config["DB_PATH"], session.get("user_id"))
    if not user or not user["is_admin"]:
        abort(404)
    lines = [
        "Current key id: "
        + current_app.config.get("SECRET_KEY_ID",
                         store.DEFAULT_KEY_ID),
    ]
    # In-flight password checks (track CE): count
    # and oldest age only, never whose checks they
    # are, so a hung check is visible without
    # naming anyone.
    inflight, oldest_age = store.ops_reauth_inflight(
        current_app.config["DB_PATH"])
    lines.append(
        "Password checks in flight across all "
        "admins: " + str(inflight)
        + (f" (oldest active check "
           f"{oldest_age} seconds; checks that "
           "stop responding release their slot "
           "within 30 seconds)"
           if inflight else ""))
    # Hidden-cost guards (track CF): blocked outbound
    # work must be visible, not silent. Counts only,
    # never recipients, URLs, or secret values.
    queue_stats = jobqueue.stats(
        current_app.config["DB_PATH"])
    lines.append(
        "Durable job queue: "
        + str(queue_stats["pending"]) + " pending, "
        + str(queue_stats["running"]) + " running, "
        + str(queue_stats["dead"]) + " dead-letter"
        + (", oldest pending "
           + str(queue_stats["oldest_pending_seconds"])
           + " seconds"
           if queue_stats["oldest_pending_seconds"]
           is not None else "")
        + (". Dead-letter reasons: "
           + ", ".join(
               name + " x" + str(count)
               for name, count in sorted(
                   queue_stats["dead_errors"].items()))
           if queue_stats["dead_errors"] else "")
        + ". Webhook and scheduled-fetch jobs "
        "persist across restarts; dead-letter jobs "
        "exhausted their retries and need the "
        "endpoint or source fixed, then a fresh "
        "alert or schedule runs again. There is "
        "no manual retry button yet: fix the "
        "cause and let the next alert or schedule "
        "create a fresh job.")
    mail_counts = mailer.counters()
    lines.append(
        "Mail this process: sent "
        + str(mail_counts["sent"])
        + ", failed " + str(mail_counts["failed"])
        + ", stopped by daily cap "
        + str(mail_counts["capped"])
        + ", stopped by circuit breaker "
        + str(mail_counts["circuit_open"])
        + " (daily cap "
        + str(mailer.daily_cap()) + ")")
    pools = mailer.pool_usage()
    lines.append(
        "Mail cap usage today by pool: alert "
        + str(pools["alert"][0]) + " of "
        + str(pools["alert"][1])
        + ", other (verification and reset) "
        + str(pools["other"][0]) + " of "
        + str(pools["other"][1])
        + " daily cap")
    mail_circuit = mailer.circuit_state()
    lines.append(
        "Mail sending: "
        + ("recovery test send running after a "
           "pause; other mail is dropped, not "
           "queued, until it resolves by "
           + (mail_circuit["probe_resume"] or "")[:16]
           .replace("T", " ")
           + " UTC. If it succeeds, sending "
           "resumes; if the provider fails again, "
           "mail pauses for another 15 minutes."
           if mail_circuit.get("probe")
           else "paused until " + mail_circuit["resume"]
           + " UTC after repeated provider "
           "failures; mail blocked while paused is "
           "dropped, not queued. Reset it below "
           "once the provider problem is fixed; "
           "resetting resumes future mail and "
           "clears the failure count, but does not "
           "resend dropped mail."
           if mail_circuit["open"]
           else "sending normally"
           + (f" ({mail_circuit['failures']} of "
              f"{mailer.CIRCUIT_FAILURES} provider "
              "failures in the last hour; sending "
              "pauses at "
              f"{mailer.CIRCUIT_FAILURES})"
              if mail_circuit["failures"] else "")))
    # Hourly-cap backfill note (track CP): fallback
    # admissions written back after a database outage,
    # count and time only, persisted with the backfill
    # so this survives a restart.
    backfill = monitor.last_webhook_backfill(
        current_app.config["DB_PATH"])
    lines.append(
        "Webhook hourly-cap backfill: "
        + (str(backfill[0])
           + " fallback admission"
           + ("" if backfill[0] == 1 else "s")
           + " written back at "
           + backfill[1][:16].replace("T", " ")
           + " UTC; the persisted hourly caps "
           "include them, so a dataset already at "
           "its cap stays stopped until its hour "
           "passes. No action needed."
           + (f" {backfill[2]} older fallback "
              "admission"
              + ("" if backfill[2] == 1 else "s")
              + " had already aged out of the "
              "hour and were not written back."
              if len(backfill) > 2 and backfill[2]
              else "")
           if backfill else
           "none recorded. Admissions granted "
           "while the database is unreachable are "
           "written back into the persisted hourly "
           "caps on recovery and noted here."))
    # Backfill history (track CR): the last ten
    # recovery events, newest first, count and time
    # only.
    for event in monitor.webhook_backfill_history(
            current_app.config["DB_PATH"])[1:]:
        lines.append(
            "Earlier backfill: "
            + str(event[0]) + " fallback admission"
            + ("" if event[0] == 1 else "s")
            + " written back at "
            + event[1][:16].replace("T", " ")
            + " UTC"
            + (f"; {event[2]} older admission"
               + ("" if event[2] == 1 else "s")
               + " aged out and were not written "
               "back."
               if len(event) > 2 and event[2]
               else "."))
    # Lifetime total (track CY): pruning the
    # history to ten events never loses the count.
    if backfill and len(backfill) > 4:
        lines.append(
            "Backfill recorded total: "
            + str(backfill[3]) + " backfill event"
            + ("" if backfill[3] == 1 else "s")
            + ", " + str(backfill[4])
            + " fallback admission"
            + ("" if backfill[4] == 1 else "s")
            + " written back in total since "
            "tracking began; events pruned before "
            "then are not counted. The list above "
            "shows the last ten events.")
    # Signing overlap counts (track DF): expired
    # previous secrets stop signing at their
    # scheduled end; the daily purge removes them
    # from the live database. Counts only. Purge
    # visibility (track DJ): last run, oldest
    # expired age, and a stuck-scheduler warning,
    # so a quiet purge and a dead scheduler no
    # longer look the same.
    overlap = store.signing_overlap_purge_status(
        current_app.config["DB_PATH"])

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
    mail_used, mail_cap = mailer.usage()
    if mail_cap and mail_used >= mail_cap * 0.8:
        lines.append(
            "Warning: mail is at " + str(mail_used)
            + " of " + str(mail_cap)
            + " sends today. At the cap, mail stops "
            "until 00:00 UTC and blocked mail is "
            "dropped, not queued.")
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
    # Request body cap (tracks DW/DX): both caps
    # live; the app cap answers declared-length
    # oversize first, so say so plainly.
    lines.append(
        "Request body cap: the app refuses request "
        "bodies over 5 MB before application "
        "processing (live). "
        "The 8 MB edge cap was applied to the live "
        "Caddyfile on Dec 15, 2026 and verified "
        "(adapted config max_size 8000000); the app "
        "cap answers declared-length oversize "
        "first, and the edge cap bounds body "
        "reading before the app (see "
        "docs/edge-body-cap.md).")
    if current_app.config.get("SECRET_KEY_PREVIOUS"):
        env_since = current_app.config.get(
            "SECRET_KEY_PREVIOUS_SINCE", "")
        corrected_since = \
            store.corrected_previous_secret_since(
                current_app.config["DB_PATH"],
                current_app.config["SECRET_KEY_PREVIOUS"])
        since = corrected_since or env_since
        age = store.previous_secret_age_days(since)
        lines.append(
            "Previous key id: "
            + current_app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID))
        lines.append(
            "Previous secret since: "
            + (since or "not recorded")
            + (f" (corrected from {env_since}; fix "
               "DATAWATCH_SECRET_PREVIOUS_SINCE to "
               "match)" if corrected_since else ""))
        lines.append(
            "Previous secret age: "
            + (f"{age} days" if age is not None
               else "unknown (record the rotation "
               "date)"))
        if age is None:
            # No recorded date (track BP): the stored
            # first sighting starts a grace clock, and
            # past it the previous secret is overdue
            # here and stops verifying at fourteen
            # days from that sighting.
            first_seen = \
                store.record_previous_secret_sighting(
                    current_app.config["DB_PATH"],
                    current_app.config["SECRET_KEY_PREVIOUS"],
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID))
            seen_age = \
                store.previous_secret_age_days(
                    first_seen)
            lines.append(
                "Rotation date unknown; previous "
                "secret first observed: "
                + first_seen
                + f" ({seen_age} days ago). This is "
                "not the rotation date.")
            seen_date = store.parse_previous_since(
                first_seen)
            if seen_date is not None:
                lines.append(
                    "Verification stops and startup "
                    "refuses after: "
                    + (seen_date.date()
                       + datetime.timedelta(
                           days=store
                           .PREVIOUS_SECRET_REFUSE_DAYS)
                       ).isoformat()
                    + " UTC unless the rotation date "
                    "is recorded or the override is "
                    "set. Forms opened before rotation "
                    "then need a reload; remove the "
                    "previous secret from the "
                    "environment to finish.")
            if seen_age is not None and seen_age > \
                    store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS:
                lines.append(
                    "Status: OVERDUE, no rotation "
                    "date recorded past the "
                    f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
                    "-day grace. Record "
                    "DATAWATCH_SECRET_PREVIOUS_SINCE "
                    "or remove the previous secret; "
                    "it stops verifying fourteen "
                    "days after first sighting.")
            else:
                lines.append(
                    "Status: in grace, record "
                    "DATAWATCH_SECRET_PREVIOUS_SINCE "
                    "within "
                    f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
                    " days of first sighting.")
        since_date = store.parse_previous_since(since)
        if since_date is not None:
            remove_by = since_date.date() + \
                datetime.timedelta(
                    days=store
                    .PREVIOUS_SECRET_WARN_DAYS)
            refuse_after = since_date.date() + \
                datetime.timedelta(
                    days=store
                    .PREVIOUS_SECRET_REFUSE_DAYS)
            lines.append(
                "Remove previous secret by: "
                + remove_by.isoformat())
            lines.append(
                "Startup refuses after: "
                + refuse_after.isoformat()
                + " without the override")
            if age is not None:
                lines.append(
                    "Status: "
                    + ("overdue" if age > store
                       .PREVIOUS_SECRET_WARN_DAYS
                       else "in window"))
        lines.append(
            "Current and previous values differ: yes")
        override_until = current_app.config.get(
            "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL", "")
        override_on = \
            store.previous_override_effective(
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE"),
                override_until)
        lines.append(
            "Previous secret override: "
            + ("ON, active exception, remove with "
               "the previous secret"
               + (f"; expires {override_until}"
                  if override_until else
                  "; no expiry recorded, set "
                  "DATAWATCH_SECRET_PREVIOUS_"
                  "OVERRIDE_UNTIL")
               if override_on
               else "EXPIRED on " + override_until
               + ", refusal and live cutoff apply"
               if current_app.config.get(
                   "SECRET_KEY_PREVIOUS_OVERRIDE")
               and override_until
               else "off"))
        expiry_date = store.parse_previous_since(
            override_until)
        far_expiry = expiry_date is not None and (
            expiry_date.date()
            - timeutil.utc_now().date()).days \
            > store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
        if override_on and (not override_until
                            or far_expiry):
            # Override with no expiry, or one so far
            # out it may as well be none (track BR):
            # past thirty days from the earliest basis
            # date the wording escalates, since nothing
            # else will end this exception soon.
            first_seen = \
                store.record_previous_secret_sighting(
                    current_app.config["DB_PATH"],
                    current_app.config["SECRET_KEY_PREVIOUS"],
                    current_app.config.get(
                        "SECRET_KEY_PREVIOUS_ID",
                        store.DEFAULT_PREVIOUS_KEY_ID))
            basis_ages = [
                basis for basis in (
                    age,
                    store.previous_secret_age_days(
                        first_seen))
                if basis is not None]
            if basis_ages and max(basis_ages) > \
                    store.PREVIOUS_OVERRIDE_ESCALATION_DAYS:
                lines.append(
                    "Status: OVERRIDE LONG-RUNNING, "
                    "the previous secret has been "
                    f"configured {max(basis_ages)} days "
                    "with an override that has "
                    + ("no expiry"
                       if not override_until else
                       f"an expiry far out "
                       f"({override_until})")
                    + ", so nothing will end this "
                    "exception soon on its own. Remove "
                    "the "
                    "previous secret and the override, "
                    "or set "
                    "DATAWATCH_SECRET_PREVIOUS_"
                    "OVERRIDE_UNTIL to a near date.")
        lines.append(
            "Previous secret verifying now: "
            + ("yes" if store
               .previous_secret_for_verification(
                   current_app.config["DB_PATH"],
                   current_app.config["SECRET_KEY_PREVIOUS"],
                   since,
                   override=current_app.config.get(
                       "SECRET_KEY_PREVIOUS_OVERRIDE",
                       False),
                   override_until=override_until,
                   previous_key_id=current_app.config.get(
                       "SECRET_KEY_PREVIOUS_ID",
                       store.DEFAULT_PREVIOUS_KEY_ID))
               else "no, past the fourteen-day "
               "limit in this running process"))
        lines.append(
            "Overdue alerts: "
            + ("configured, one a day to "
               "DATAWATCH_OPS_WEBHOOK_URL once the "
               "previous secret passes seven days"
               if current_app.config.get("OPS_WEBHOOK_URL")
               else "not configured; set "
               "DATAWATCH_OPS_WEBHOOK_URL to get one "
               "plain alert a day once the previous "
               "secret passes seven days"))
        snoozed_until = store\
            .previous_secret_alert_snoozed_until(
                current_app.config["DB_PATH"],
                current_app.config["SECRET_KEY_PREVIOUS"])
        lines.append(
            "Overdue alert snooze: "
            + (f"snoozed through {snoozed_until} UTC; "
               "the alert resumes the next day. The "
               "fourteen-day cutoff is unaffected."
               if snoozed_until else "not snoozed"))
        lines.append(
            "Cleanup removes DATAWATCH_SECRET_"
            "PREVIOUS, DATAWATCH_SECRET_PREVIOUS_"
            "KEY_ID, DATAWATCH_SECRET_PREVIOUS_"
            "SINCE, and any override together, "
            "then restart.")
    else:
        lines.append(
            "Previous secret: not configured "
            "(no rotation window open)")
        if current_app.config.get(
                "SECRET_KEY_PREVIOUS_SINCE") or \
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE") or \
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE_"
                    "UNTIL"):
            lines.append(
                "Leftover previous-secret date or "
                "override is set without a previous "
                "secret. Remove it so the next "
                "rotation does not inherit it.")
    token = escape(generate_csrf())
    forms = (
        '<form method="post" '
        'action="/admin/ops/reset-mail-circuit">'
        f'<input type="hidden" name="csrf_token" '
        f'value="{token}">'
        "<p>Reset the mail pause. Use this once "
        "the provider problem is fixed so future "
        "mail resumes now instead of at the end "
        "of the pause; dropped mail is not "
        "resent. The daily cap still stops "
        "volume, and the reset is audited.</p>"
        '<p><label>Confirm your password '
        '<input type="password" name="password" '
        'autocomplete="current-password" '
        "required></label> "
        '<button type="submit">'
        "Reset mail pause"
        "</button></p></form>")
    if current_app.config.get("SECRET_KEY_PREVIOUS"):
        forms += (
            '<form method="post" '
            'action="/admin/ops/snooze">'
            f'<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            "<p>Snooze the daily overdue alert for "
            "this previous secret. Snoozing silences "
            "the webhook reminder only; it does not "
            "extend verification, silence this page, "
            "or prevent startup refusal past "
            "fourteen days.</p><p>Snooze for "
            '<label><input type="radio" name="days" '
            'value="1" checked> 1 day</label> '
            '<label><input type="radio" name="days" '
            'value="3"> 3 days</label> '
            '<label><input type="radio" name="days" '
            'value="7"> 7 days</label></p>'
            "<p>Snoozing cannot cover the final two "
            "days before the fourteen-day cutoff "
            "unless the override is on. With the "
            "override on, the previous secret also "
            "keeps verifying past fourteen days, so "
            "snoozing then silences the last "
            "escalation.</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            "required></label> "
            '<button type="submit">Snooze alert'
            "</button></p></form>"
            '<form method="post" '
            'action="/admin/ops/correct-since">'
            f'<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            "<p>Correct the rotation date if "
            "DATAWATCH_SECRET_PREVIOUS_SINCE was "
            "recorded too old. The corrected date "
            "cannot be later than the first sighting, "
            "the first day this deployment saw this "
            "secret configured. The correction takes "
            "effect immediately and persists across "
            "restarts until the environment variable "
            "is fixed to match; moving the date "
            "earlier can stop verification at once "
            "past fourteen days."
            "</p>"
            '<p><label>Corrected date '
            '<input type="date" name="corrected_since" '
            "required></label> "
            "<label>Reason "
            '<input type="text" name="reason" '
            'maxlength="200" required></label></p>'
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            "required></label> "
            '<button type="submit">Save correction'
            "</button></p></form>")
    response = Response(
        "<!doctype html><title>Ops</title><pre>"
        + str(escape("\n".join(lines)))
        + "</pre>" + forms,
        mimetype="text/html",
    )
    response.headers["Cache-Control"] = "no-store"
    return response

def _ops_admin():
    user = store.get_user_by_id(
        current_app.config["DB_PATH"], session.get("user_id"))
    if not user or not user["is_admin"]:
        abort(404)
    return user

# Step-up re-auth (track BV): snoozing the overdue
# alert and correcting the rotation date change how
# long a retired secret stays trusted, so both ask
# for the admin password again. Failures are rate
# limited per admin in the database and
# audited.
def _ops_retry_form(action, locked=False):
    """Rebuild the submitted ops form with its values
    kept (track BX), so a failed or locked password
    check does not lose the snooze length or the
    corrected date and reason. The password field is
    always blank."""
    token = escape(generate_csrf())
    if action == "reset_mail_circuit":
        return (
            '<form method="post" '
            'action="/admin/ops/reset-mail-circuit">'
            '<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            "<p>Reset the mail pause. Dropped mail "
            "is not resent.</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            + ("disabled" if locked else "required")
            + "></label> "
            '<button type="submit"'
            + (" disabled" if locked else "")
            + ">Reset mail pause"
            "</button></p></form>")
    if action == "snooze":
        days = request.form.get("days", "")
        radios = "".join(
            '<label><input type="radio" name="days" '
            f'value="{value}"'
            + (" checked" if days == str(value)
               else "")
            + f"> {value} day"
            + ("s" if value > 1 else "")
            + "</label> "
            for value in (1, 3, 7))
        return (
            '<form method="post" '
            'action="/admin/ops/snooze">'
            '<input type="hidden" name="csrf_token" '
            f'value="{token}">'
            f"<p>Snooze for {radios}</p>"
            '<p><label>Confirm your password '
            '<input type="password" name="password" '
            'autocomplete="current-password" '
            + ("disabled" if locked else "required")
            + "></label> "
            '<button type="submit"'
            + (" disabled" if locked else "")
            + ">Snooze alert"
            "</button></p></form>")
    return (
        '<form method="post" '
        'action="/admin/ops/correct-since">'
        '<input type="hidden" name="csrf_token" '
        f'value="{token}">'
        '<p><label>Corrected date '
        '<input type="date" name="corrected_since" '
        'value="'
        + str(escape(request.form.get(
            "corrected_since", "")))
        + '" required></label> '
        "<label>Reason "
        '<input type="text" name="reason" '
        'maxlength="200" value="'
        + str(escape(request.form.get("reason", "")))
        + '" required></label></p>'
        '<p><label>Confirm your password '
        '<input type="password" name="password" '
        'autocomplete="current-password" '
        + ("disabled" if locked else "required")
        + "></label> "
        '<button type="submit"'
        + (" disabled" if locked else "")
        + ">Save correction"
        "</button></p></form>")

def _ops_reauth(user, action):
    # The failure limit lives in the database
    # (track BX), so restarting the app cannot
    # reset it.
    db_path = current_app.config["DB_PATH"]
    # Same hashed client-address key as the login
    # throttle (track BY): trusted forwarded address
    # handling lives in edge.client_ip.
    ip_key = hashlib.sha256(
        ("ops-ip:" + edge.client_ip()).encode(
            "utf-8")).hexdigest()
    spray_scope, spray_unlock = \
        store.ops_reauth_spray_locked(db_path, ip_key)
    if spray_scope:
        store.audit_ops_reauth_spray_lock(
            db_path, user["id"], action, spray_scope)
        where = (
            "from this network address"
            if spray_scope == "ip" else
            "across all admin accounts")
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            "Too many failed password checks "
            + where
            + ". Password confirmation for ops "
            "actions is locked until "
            + (spray_unlock or "15 minutes from the "
               "first failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "ops actions, so failed checks for one "
            "action count toward the others. Your "
            "session and signing in "
            "are not affected. If you did not make "
            "these attempts, review recent account "
            "activity. Your entries are kept below; "
            "refresh this page once the lock ends, "
            "check them, and resubmit.</pre>"
            + _ops_retry_form(action, locked=True)
            + '<p><a href="/admin/ops">Back to the '
            "ops page</a></p>",
            mimetype="text/html", status=429)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Retry-After"] = "900"
        return response
    if store.ops_reauth_locked(db_path, user["id"]):
        _count, unlock = \
            store.ops_reauth_failures_in_window(
                db_path, user["id"])
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            "Too many failed or interrupted password "
            "checks. Closing, refreshing, or losing "
            "connection during a check counts as "
            "interrupted after a small allowance. "
            "Password confirmation for ops actions "
            "is locked until "
            + (unlock or "15 minutes from the first "
               "failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "ops actions, so failed checks for one "
            "action count toward the others. Your "
            "session and signing in "
            "are not affected. If the rotation date "
            "itself is wrong, fixing "
            "DATAWATCH_SECRET_PREVIOUS_SINCE in the "
            "environment and restarting works "
            "without this page. Your entries are "
            "kept below; check them before "
            "resubmitting once the lock ends.</pre>"
            + _ops_retry_form(action, locked=True)
            + '<p><a href="/admin/ops">Back to the '
            "ops page</a></p>",
            mimetype="text/html", status=429)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Retry-After"] = "900"
        return response
    # Reserve an attempt slot before verification
    # (track BY review): the reservation holds an
    # in-flight slot while the password check runs
    # (track CE), so parallel guesses cannot burst
    # past the in-flight caps before failures are
    # recorded, and hung checks never become a
    # failure lockout.
    reserved = store.record_ops_reauth_failure(
        db_path, user["id"], ip_key=ip_key,
        reserve=True)
    if reserved is None:
        # Separate a busy refusal from a lockout
        # (track CE): if no failure cap is hit, the
        # in-flight slots are full of checks still
        # running or hung, and waiting half a
        # minute is the whole remedy.
        spray_scope, _unlock = \
            store.ops_reauth_spray_locked(
                db_path, ip_key)
        if not spray_scope and not \
                store.ops_reauth_locked(
                    db_path, user["id"]):
            store.audit_ops_reauth_inflight_refusal(
                db_path, user["id"], action)
            scope = store.ops_reauth_inflight_scope(
                db_path, user["id"], ip_key)
            where = {
                "admin": "for your account",
                "ip": "from this network address",
                "global": "across all admin "
                          "accounts",
            }.get(scope, "")
            retry_at = (
                timeutil.utc_now()
                + datetime.timedelta(seconds=30)
            ).strftime("%H:%M:%S UTC")
            response = Response(
                "<!doctype html><title>Ops</title>"
                "<pre>Too many password checks are "
                "already in flight"
                + (f" {where}" if where else "")
                + ". This is not a lockout and does "
                "not count toward your "
                "password-failure limit: checks that "
                "stop responding release their slot "
                "within 30 seconds. Try again after "
                + retry_at
                + "; retrying sooner does not extend "
                "the wait. Your entries below are "
                "kept; only the password needs "
                "typing again. Your session and "
                "signing in are not affected."
                "</pre>"
                + _ops_retry_form(action)
                + '<p><a href="/admin/ops">Back to '
                "the ops page</a></p>",
                mimetype="text/html", status=429)
            response.headers["Cache-Control"] = \
                "no-store"
            response.headers["Retry-After"] = "30"
            return response
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            "Too many failed or interrupted password "
            "checks. Password confirmation for ops "
            "actions is locked for up to "
            "15 minutes; attempts during the lock "
            "do not extend it. Your session and "
            "signing in are not affected. Your "
            "entries are kept below; refresh this "
            "page once the lock ends, check them, "
            "and resubmit.</pre>"
            + _ops_retry_form(action, locked=True)
            + '<p><a href="/admin/ops">Back to the '
            "ops page</a></p>",
            mimetype="text/html", status=429)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Retry-After"] = "900"
        return response
    # Heartbeat the reservation lease while the
    # password check runs (track CC): a slow verify
    # under load keeps its slot instead of expiring
    # and admitting an extra guessing wave. The
    # store bounds the total extension, and a failed
    # heartbeat never blocks the check itself.
    heartbeat_stop = threading.Event()

    def _heartbeat():
        while not heartbeat_stop.wait(10):
            try:
                extended = \
                    store.heartbeat_ops_reauth_reservation(
                        db_path, reserved)
            except sqlite3.Error:
                # Transient lock contention is the
                # plausible stall (track CE review):
                # retry on the next tick instead of
                # giving up the lease.
                continue
            if not extended:
                # Lease bound reached or reservation
                # settled: nothing left to extend.
                break

    heartbeat_thread = threading.Thread(
        target=_heartbeat, daemon=True)
    heartbeat_thread.start()
    try:
        password_ok = auth.verify_password(
            request.form.get("password", ""),
            user["password_hash"])
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
    if not password_ok:
        # The reserved slot becomes a recorded
        # failure for the full window (track CA);
        # unconfirmed reservations expire in half
        # a minute, so a crash mid-check is cheap.
        store.confirm_ops_reauth_failure(
            db_path, reserved, user_id=user["id"],
            ip_key=ip_key)
        store.audit_ops_reauth_failure(
            db_path, user["id"], action)
        failures, _unlock = \
            store.ops_reauth_failures_in_window(
                db_path, user["id"])
        left = max(
            0, store.OPS_REAUTH_LIMIT - failures)
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            "That password did not match, so nothing "
            "was saved. Your entries are kept "
            "below; only the password needs typing "
            "again. "
            + (f"{left} attempt"
               + ("s" if left != 1 else "")
               + " left before a 15-minute lock."
               if left else
               "That was the last attempt; password "
               "confirmation is now locked for "
               "15 minutes.")
            + "</pre>"
            + _ops_retry_form(action)
            + '<p><a href="/admin/ops">Back to the '
            "ops page</a></p>",
            mimetype="text/html", status=403)
        response.headers["Cache-Control"] = "no-store"
        return response
    store.release_ops_reauth_attempt(
        db_path, reserved)
    store.reset_ops_reauth_failures(
        db_path, user["id"],
        before_row_id=reserved)
    return None

def ops_reset_mail_circuit():
    # Operator reset (track CL): admin only, audited
    # in mailer.reset_circuit with the actor. Step-up
    # password (track CN) through the same limiter as
    # snooze and correction, so a stolen admin
    # session cannot reopen mail sending alone.
    user = _ops_admin()
    refused = _ops_reauth(user, "reset_mail_circuit")
    if refused is not None:
        return refused
    mailer.reset_circuit(actor_user_id=user["id"])
    return redirect("/admin/ops")

def ops_snooze():
    user = _ops_admin()
    if not current_app.config.get("SECRET_KEY_PREVIOUS"):
        abort(404)
    refused = _ops_reauth(user, "snooze")
    if refused is not None:
        return refused
    try:
        days = int(request.form.get("days", ""))
    except ValueError:
        days = 0
    until = store.snooze_previous_secret_alert(
        current_app.config["DB_PATH"],
        current_app.config["SECRET_KEY_PREVIOUS"],
        current_app.config.get(
            "SECRET_KEY_PREVIOUS_ID",
            store.DEFAULT_PREVIOUS_KEY_ID),
        days=days, actor_user_id=user["id"],
        since_text=current_app.config.get(
            "SECRET_KEY_PREVIOUS_SINCE", ""),
        override=current_app.config.get(
            "SECRET_KEY_PREVIOUS_OVERRIDE", False),
        override_until=current_app.config.get(
            "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL",
            ""))
    if not until:
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            "That snooze was not saved. Either the "
            "seven-day total snooze limit for this "
            "secret is used up, or the snooze would "
            "cover the final two days before the "
            "fourteen-day cutoff, which needs the "
            "override. Try a shorter snooze, or "
            "remove the previous secret instead."
            "</pre>"
            '<p><a href="/admin/ops">Back to the '
            "ops page</a></p>",
            mimetype="text/html", status=400)
        response.headers["Cache-Control"] = "no-store"
        return response
    return redirect("/admin/ops")

def ops_correct_since():
    user = _ops_admin()
    if not current_app.config.get("SECRET_KEY_PREVIOUS"):
        abort(404)
    refused = _ops_reauth(user, "correct_since")
    if refused is not None:
        return refused
    ok, error = store.correct_previous_secret_since(
        current_app.config["DB_PATH"],
        current_app.config["SECRET_KEY_PREVIOUS"],
        current_app.config.get(
            "SECRET_KEY_PREVIOUS_ID",
            store.DEFAULT_PREVIOUS_KEY_ID),
        corrected_since=request.form.get(
            "corrected_since", ""),
        reason=request.form.get("reason", ""),
        actor_user_id=user["id"])
    if not ok:
        response = Response(
            "<!doctype html><title>Ops</title><pre>"
            + str(escape(error))
            + '</pre><p><a href="/admin/ops">Back to '
            "the ops page</a></p>",
            mimetype="text/html", status=400)
        response.headers["Cache-Control"] = "no-store"
        return response
    return redirect("/admin/ops")


def register(app):
    """Add the ops routes with their original bare endpoint names."""
    app.add_url_rule("/admin/ops", "ops_note", ops_note)
    app.add_url_rule("/admin/ops/reset-mail-circuit",
                     "ops_reset_mail_circuit",
                     ops_reset_mail_circuit, methods=["POST"])
    app.add_url_rule("/admin/ops/snooze", "ops_snooze",
                     ops_snooze, methods=["POST"])
    app.add_url_rule("/admin/ops/correct-since",
                     "ops_correct_since",
                     ops_correct_since, methods=["POST"])
