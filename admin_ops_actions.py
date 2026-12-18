"""Admin ops POST actions (track GJ).

Extracted verbatim from admin_ops.py: the step-up re-auth gate and
the three ops actions it guards (mail circuit reset, overdue alert
snooze, rotation date correction). admin_ops re-exports every name
here and registers the routes with their original bare endpoint
names, so callers are unchanged. admin_ops_actions is canonical
for patching these functions.
"""

from flask import (
    Response,
    abort,
    current_app,
    redirect,
    request,
    session,
)
from markupsafe import escape

import mailer
import store
from admin_ops_reauth import (  # noqa: F401  (re-exported)
    _ops_reauth,
    _ops_retry_form,
)


def _ops_admin():
    user = store.get_user_by_id(
        current_app.config["DB_PATH"], session.get("user_id"))
    if not user or not user["is_admin"]:
        abort(404)
    return user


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

