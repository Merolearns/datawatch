"""Admin ops step-up re-auth refusal responses (track PW).

Extracted verbatim from admin_ops_reauth.py: the five response
builders for the spray lock, the per-admin failure lock, the
in-flight refusal, the busy lock, and the wrong-password reply.
admin_ops_reauth re-exports every name and its gate calls them
unchanged. This leaf is canonical for patching the response
bodies; patch admin_ops_reauth for the gate itself.
"""

import datetime

from flask import Response

import admin_ops_retry_form
import timeutil

_ops_retry_form = admin_ops_retry_form._ops_retry_form


def _spray_lock_response(action, spray_scope, spray_unlock):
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


def _failure_lock_response(action, unlock):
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


def _inflight_refusal_response(action, scope):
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


def _busy_lock_response(action):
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


def _wrong_password_response(action, left):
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
