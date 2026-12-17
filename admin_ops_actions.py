"""Admin ops POST actions (track GJ).

Extracted verbatim from admin_ops.py: the step-up re-auth gate and
the three ops actions it guards (mail circuit reset, overdue alert
snooze, rotation date correction). admin_ops re-exports every name
here and registers the routes with their original bare endpoint
names, so callers are unchanged. admin_ops_actions is canonical
for patching these functions.
"""

import datetime
import hashlib
import sqlite3
import threading

from flask import (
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
import mailer
import store
import timeutil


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

