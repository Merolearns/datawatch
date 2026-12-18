"""Admin ops note page (track GZ).

Extracted verbatim from admin_ops.py: the /admin/ops operator note
(key generations, guard and backup status). admin_ops re-exports
ops_note and registers it under its original bare endpoint name, so
callers are unchanged. admin_ops_note is canonical: patch names here,
not through admin_ops.
"""


from flask import (
    Response,
    abort,
    current_app,
    session,
)
from flask_wtf.csrf import generate_csrf
from markupsafe import escape

import jobqueue
import mailer
import store
from admin_ops_note_sections import (
    _backfill_lines,
    _backup_lines,
    _mail_lines,
    _overlap_lines,
    _previous_secret_lines,
)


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
    lines.extend(_mail_lines())
    lines.extend(_backfill_lines(
        current_app.config["DB_PATH"]))
    lines.extend(_overlap_lines(
        current_app.config["DB_PATH"]))
    mail_used, mail_cap = mailer.usage()
    if mail_cap and mail_used >= mail_cap * 0.8:
        lines.append(
            "Warning: mail is at " + str(mail_used)
            + " of " + str(mail_cap)
            + " sends today. At the cap, mail stops "
            "until 00:00 UTC and blocked mail is "
            "dropped, not queued.")
    lines.extend(_backup_lines())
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
    lines.extend(_previous_secret_lines())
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
