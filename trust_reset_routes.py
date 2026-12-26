"""Password reset routes (track TB).

register(app, db_path) adds the enumeration-safe password reset
request route and the reset confirm route with their original
endpoints, at the exact position trust_email_routes.register used to
define them inline. The per-process reset gate (lock plus timestamp
deque) is created here, once per register call, exactly as before.

Patch names in this module, not trust_email_routes, for the reset
bodies: trust_email_routes keeps only a re-export of register under
the name register_reset_routes. The view functions are register()
closures, so no name-based patch seam existed before or exists now;
the module-level register pickles under the trust_reset_routes path,
which did not exist before this split.
"""

import threading
import time
from collections import deque

from flask import redirect, render_template, request, session, url_for

import auth
import mailer
import store
from trust_helpers import send_reset_email


def register(app, db_path):
    reset_lock = threading.Lock()
    reset_gate = {"times": deque()}

    @app.route("/password-reset", methods=["GET", "POST"])
    def password_reset_request():
        if not mailer.is_enabled():
            return render_template(
                "email.html",
                mode="reset_unavailable",
                title="Reset your password",
                message=None,
                token=None,
            )
        if request.method == "GET":
            return render_template(
                "email.html",
                mode="reset_request",
                title="Reset your password",
                message=None,
                token=None,
            )
        # Enumeration-safe: the response is identical whether or not a
        # verified account matches, and whether the address is even
        # well formed. Rate limits only stop the send, never change the
        # response.
        now = time.time()
        recent = [hit for hit in session.get("reset_times", []) if hit > now - 3600]
        session["reset_times"] = recent + [now]
        with reset_lock:
            mono = time.monotonic()
            times = reset_gate["times"]
            while times and times[0] <= mono - 3600:
                times.popleft()
            global_ok = len(times) < 120
            if global_ok:
                times.append(mono)
        if len(recent) < 5 and global_ok:
            email, _error = mailer.normalize_email(request.form.get("email", ""))
            if email:
                user = store.get_user_by_email(db_path, email)
                if user and user.get("email_verified_at"):
                    send_reset_email(db_path, user)
        return render_template(
            "email.html",
            mode="message",
            title="Reset your password",
            message="If an account with that verified email exists, a reset "
            "link is on its way. It works once and expires in 30 minutes.",
            token=None,
        )

    @app.route("/password-reset/<token>", methods=["GET", "POST"])
    def password_reset_confirm(token):
        invalid = render_template(
            "email.html",
            mode="message",
            title="Reset your password",
            message="This reset link is invalid, expired, or already used. "
            "Request a new one if you still need it.",
            token=None,
        )
        live = store.peek_email_token(db_path, token, "reset")
        if live is None:
            return invalid
        if request.method == "GET":
            return render_template(
                "email.html",
                mode="reset_form",
                title="Reset your password",
                message=None,
                token=token,
                error=None,
            )
        new = request.form.get("new_password", "")
        error = None
        if not auth.valid_new_password(new):
            error = auth.NEW_PASSWORD_ERROR
        elif new != request.form.get("confirm_password", ""):
            error = "New passwords do not match."
        # No must-differ check here: it would turn the reset form into
        # an oracle for the current password for anyone holding a link.
        if error:
            # A form mistake must not burn the single-use token.
            return render_template(
                "email.html",
                mode="reset_form",
                title="Reset your password",
                message=None,
                token=token,
                error=error,
            ), 400
        row = store.consume_email_token(db_path, token, "reset")
        if row is None or store.get_user_by_id(db_path, row["user_id"]) is None:
            return invalid
        store.change_password(db_path, row["user_id"], auth.hash_password(new))
        store.invalidate_email_tokens(db_path, row["user_id"])
        # Every session, including this browser's, is signed out: the
        # session_version bump rejects other sessions, and clearing here
        # drops any login this browser held.
        session.clear()
        return redirect(url_for("login"))
