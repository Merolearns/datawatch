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
"""

import hashlib
import threading
import time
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
import checker
import edge
import mailer
import pilot
import route_helpers
import store
import trust


class LoginRateLimiter:
    # In-memory and keyed by design: state resets on restart and
    # is per-process, which is sound only because the Dockerfile runs a
    # single gunicorn worker. Tracked keys are capped so a flood of
    # distinct keys cannot grow the map without bound. One instance
    # keys on (username, client IP) pairs, another on client IPs.
    def __init__(self, max_tracked=10000, limit=5):
        self._failures = {}
        self._lock = threading.Lock()
        self._max_tracked = max_tracked
        self._limit = limit

    def _prune(self, username, now):
        failures = self._failures.get(username)
        if failures is not None:
            while failures and failures[0] <= now - 900:
                failures.popleft()
            if not failures:
                del self._failures[username]
        return failures

    def is_locked(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            return failures is not None and len(failures) >= self._limit

    def record_failure(self, username, now=None):
        with self._lock:
            now = time.monotonic() if now is None else now
            failures = self._prune(username, now)
            if failures:
                # Already locked: extra failures must not extend the lock
                # or grow the deque.
                if len(failures) < self._limit:
                    failures.append(now)
                return
            while len(self._failures) >= self._max_tracked:
                # Evict the oldest-inserted entry to stay bounded.
                del self._failures[next(iter(self._failures))]
            self._failures[username] = deque([now])

    def reset(self, username):
        with self._lock:
            self._failures.pop(username, None)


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
