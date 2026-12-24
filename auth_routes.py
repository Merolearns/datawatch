"""Authentication routes (track FB).

Extracted verbatim from app.py (register, login, logout, the
signup gate, and the login rate limiter) with no behavior change:
same URLs, methods, and endpoint names. Mechanical edits only:
the create_app closure db_path reads current_app.config["DB_PATH"],
app.config and app.logger read current_app, route decorators
became the explicit register() table below, and the per-app
limiter and signup-gate state lives in app.extensions (created in
register(), exactly where the routes originally sat, so rule
order is preserved). The measurement emit is the shared
route_helpers.measurement_emit, the same function app.py passed
in before (track EZ). app.py re-exports LoginRateLimiter.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint
endpoints and these bare endpoint names predate the extraction;
they are pinned by tests/test_auth_routes_fb.py.

Track PH moved the registration body (the signup gate view and
_register_user) into auth_register.py; register_view stays here
as a thin wrapper so the registered view keeps this module as
its home, and _register_user is re-exported identically.
"""

import hashlib
import threading
import urllib.parse
from collections import deque

from flask import (
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import auth
import auth_register
import checker
import edge
import pilot
import store
import trust

from auth_rate_limiter import LoginRateLimiter  # noqa: F401  (re-exported)
from auth_register import _register_user  # noqa: F401  (re-exported)


def register_view():
    # Thin wrapper (track PH): the body lives in auth_register;
    # this wrapper keeps the registered view's home in
    # auth_routes, as pinned by tests/test_auth_routes_fb.py.
    # Patch auth_register.register_view for body behavior.
    return auth_register.register_view()

def _safe_next(value):
    # Local paths only, validated after decoding so encoded
    # slashes and control characters cannot smuggle a host.
    if not value or len(value) > 512:
        return None
    decoded = urllib.parse.unquote(value)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        return None
    if "\\" in decoded or not decoded.startswith("/"):
        return None
    if decoded.startswith("//") or decoded.startswith("/\\"):
        return None
    parts = urllib.parse.urlsplit(decoded)
    if parts.scheme or parts.netloc:
        return None
    if parts.path in ("/logout", "/login", "/register"):
        return None
    return value

def login():
    limiters = current_app.extensions["login_limiters"]
    login_limiter = limiters["pair"]
    ip_login_limiter = limiters["ip"]
    account_login_limiter = limiters["account"]
    error = None
    if request.method == "POST":
        username = store.normalize_identity(request.form.get("username", ""))
        password = request.form.get("password", "")
        # Layered throttle: failures lock the (username, client
        # IP) pair at 5 and the client IP alone at 30, both per
        # 15 minutes. Keying the account lock to the pair means
        # an attacker cannot lock a victim out from another
        # address, and the per-IP cap still stops one address
        # spraying many usernames. The 429 wording is identical
        # for unknown usernames, so neither layer enumerates.
        ip_key = hashlib.sha256(
            ("ip:" + edge.client_ip()).encode("utf-8")).digest()
        limiter_key = hashlib.sha256(
            (username + "\x00").encode("utf-8") + ip_key).digest()
        account_key = hashlib.sha256(
            ("account:" + username).encode("utf-8")).digest()
        if (login_limiter.is_locked(limiter_key)
                or ip_login_limiter.is_locked(ip_key)
                or account_login_limiter.is_locked(account_key)):
            current_app.logger.info("event=login_rate_limited")
            return render_template(
                "auth.html",
                mode="login",
                username=username,
                error="Too many failed login attempts. Try again in 15 minutes.",
            ), 429
        user = store.get_user(current_app.config["DB_PATH"], username)
        if user is None:
            # Same PBKDF2 work as a wrong password, so timing
            # does not reveal which usernames exist.
            auth.verify_dummy(password)
            password_ok = False
        else:
            password_ok = auth.verify_password(
                password, user["password_hash"]
            )
        if not password_ok:
            login_limiter.record_failure(limiter_key)
            ip_login_limiter.record_failure(ip_key)
            account_login_limiter.record_failure(account_key)
            current_app.logger.info("event=login_failed")
            error = "Wrong username or password."
        else:
            if auth.needs_rehash(user["password_hash"]):
                store.update_password_hash(
                    current_app.config["DB_PATH"], user["id"], auth.hash_password(password)
                )
            login_limiter.reset(limiter_key)
            account_login_limiter.reset(account_key)
            current_app.logger.info("event=login_success")
            # Fresh cross-tab clear salt per sign-in
            # (track CM): never inherit a salt
            # planted before authentication.
            session.pop("carry_clear_salt", None)
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            trust.stamp_session(user)
            if pilot.beta_acceptance_state(
                    current_app.config["DB_PATH"], user["id"],
                    user["username"])["blocked"]:
                return redirect("/beta-accept?next=/")
            pending = checker.claim_pending_contract(current_app.config["DB_PATH"], user["id"])
            return redirect(
                pending or _safe_next(request.args.get("next"))
                or url_for("dashboard"))
    notice = None
    if request.method == "GET" and \
            session.pop("session_invalidated", None):
        notice = (
            "You were signed out because your password "
            "was changed or your session ended. Sign in "
            "again; any builder draft in this browser "
            "will be offered back.")
    return render_template(
        "auth.html", mode="login", error=error,
        notice=notice,
        username=(store.normalize_identity(
            request.form.get("username", ""))
            if request.method == "POST" else ""))

def logout():
    session.clear()
    return redirect(url_for("login"))


def register(app):
    if "login_limiters" in app.extensions:
        # A second registration must not reset throttling or
        # reopen the signup gate on a live app (review, FB).
        raise RuntimeError("auth routes already registered")
    # Layered login throttle (see login()): pair, IP, and the
    # aggregate account brake. Per-app state, as before.
    app.extensions["login_limiters"] = {
        "pair": LoginRateLimiter(),
        "ip": LoginRateLimiter(limit=30),
        # Aggregate brake: pair/IP limits stop single-address
        # attacks; this high username-only ceiling only bites
        # distributed credential stuffing (100 failures/15min),
        # where a temporary lock is the lesser harm. Success
        # resets pair and aggregate, never the IP counter, so
        # interleaved valid logins cannot refill an attacker IP
        # budget.
        "account": LoginRateLimiter(limit=100),
    }
    app.extensions["signup_lock"] = threading.Lock()
    app.extensions["signup_gate"] = {"active": 0, "times": deque()}
    app.add_url_rule("/register", endpoint="register",
                     view_func=register_view, methods=["GET", "POST"])
    app.add_url_rule("/login", endpoint="login",
                     view_func=login, methods=["GET", "POST"])
    app.add_url_rule("/logout", endpoint="logout",
                     view_func=logout, methods=["POST"])
