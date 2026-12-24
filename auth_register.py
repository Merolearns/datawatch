"""Registration routes (track PH).

Extracted verbatim from auth_routes.py: the signup gate view and
the user-creation helper behind it, with no behavior change. Same
URLs, methods, endpoint names, signup rate limits, and session
handling. auth_routes keeps a thin register_view wrapper with the
exact original signature so the registered view still lives in
auth_routes (pinned by tests/test_auth_routes_fb.py), and it
re-exports _register_user identically. This leaf is the canonical
patch target for the registration body: patch auth_register for
body behavior, auth_routes.register_view for the view seam.
This leaf never imports auth_routes.
"""

import time

from flask import (
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import auth
import checker
import mailer
import pilot
import route_helpers
import store
import trust


def register_view():
    signup_lock = current_app.extensions["signup_lock"]
    signup_gate = current_app.extensions["signup_gate"]
    if request.method == "GET":
        return render_template("auth.html", mode="register", error=None)
    raw_username = request.form.get("username", "")
    username = store.normalize_identity(raw_username) if len(raw_username) <= 256 else ""
    email, email_error = mailer.normalize_email(request.form.get("email", ""))
    password = request.form.get("password", "")
    if len(raw_username) > 256:
        error = "Username input can have up to 256 characters."
    elif not 3 <= len(username) <= 64:
        error = "Normalized username must be 3 to 64 characters."
    elif not auth.valid_new_password(password):
        error = auth.NEW_PASSWORD_ERROR
    elif email_error:
        error = email_error
    else:
        error = None
    if error:
        return render_template("auth.html", mode="register", error=error)
    now = time.time()
    recent = [hit for hit in session.get("signup_times", []) if hit > now - 3600]
    if len(recent) >= current_app.config.get("SIGNUP_RATE_LIMIT", 5):
        return render_template("auth.html", mode="register",
                               error="Too many signup attempts this hour."), 429
    session["signup_times"] = recent + [now]
    with signup_lock:
        now = time.monotonic()
        times = signup_gate["times"]
        while times and times[0] <= now - 3600:
            times.popleft()
        if (len(times) >= current_app.config.get("SIGNUP_GLOBAL_HOURLY", 120)
                or signup_gate["active"] >= current_app.config.get("SIGNUP_MAX_CONCURRENT", 2)):
            return render_template("auth.html", mode="register",
                                   error="Signup is busy. Try again later."), 429
        signup_gate["active"] += 1
        times.append(now)
    try:
        return _register_user(username, password, email)
    finally:
        with signup_lock:
            signup_gate["active"] -= 1

def _register_user(username, password, email=None):
    error = None
    try:
        user_id = store.create_user(
            current_app.config["DB_PATH"], username, auth.hash_password(password), email=email
        )
        # Fresh cross-tab clear salt per sign-in
        # (track CM): never inherit a salt
        # planted before authentication.
        session.pop("carry_clear_salt", None)
        pilot.mark_beta_acceptance_required(
            current_app.config["DB_PATH"], user_id, username)
        if (request.form.get("accept_beta") == "1"
                and request.form.get(
                    "accept_limits") == "1"):
            pilot.record_beta_acceptance(
                current_app.config["DB_PATH"], user_id, pilot._ip_hash(),
                username, method="registration")
        session["user_id"] = user_id
        session["username"] = username
        new_user = store.get_user_by_id(current_app.config["DB_PATH"], user_id)
        trust.stamp_session(new_user)
        # No-ops until a real mail transport is configured; the
        # address is stored unverified either way.
        trust.send_verification_email(current_app.config["DB_PATH"], new_user)
        attribution_at = session.get("measurement_template_at", 0)
        attribution_fresh = (
            isinstance(attribution_at, (int, float))
            and 0 <= time.time() - attribution_at <= 30 * 86400
        )
        route_helpers.measurement_emit(
            "signup_completed",
            {
                "signup_source": "checker_save"
                if session.get("pending_contract_token")
                else session.get("measurement_signup_source", "direct")
                if attribution_fresh
                else "direct",
                "template_slug": session.get("measurement_template_slug")
                if attribution_fresh
                or session.get("pending_contract_token")
                else None,
            },
            user_id=user_id,
        )
        if pilot.beta_acceptance_state(
                current_app.config["DB_PATH"], user_id, username)["blocked"]:
            return redirect("/beta-accept?next=/")
        pending = checker.claim_pending_contract(current_app.config["DB_PATH"], user_id)
        return redirect(pending or url_for("dashboard"))
    except ValueError as e:
        error = str(e)
    return render_template("auth.html", mode="register", error=error)
