"""Account email and password reset routes (track KB).

register(app, db_path, login_required, account_page, confirm_password)
adds the account email, email verification, and password reset routes
with their original endpoints. Patch names in this module, not
trust_account_routes, for tests.
"""

import threading
import time
from collections import deque

from flask import redirect, render_template, request, session, url_for

import auth
import mailer
import store
from trust_helpers import send_reset_email, send_verification_email


def register(app, db_path, login_required, account_page, confirm_password):
    @app.route("/account/email", methods=["POST"])
    @login_required
    def account_email():
        user = store.get_user_by_id(db_path, session["user_id"])
        error = confirm_password(
            user,
            request.form.get("password", ""),
            "Password is wrong. Email was not changed.",
        )
        if error:
            return error
        email, email_error = mailer.normalize_email(request.form.get("email", ""))
        if email_error:
            return account_page(email_error, status=400)
        if email == user.get("email"):
            return account_page(message="That is already your email address.")
        try:
            store.set_user_email(db_path, user["id"], email)
        except ValueError:
            return account_page(
                "That email address is already in use by another account.",
                status=400,
            )
        if not email:
            return account_page(message="Email address removed.")
        if not mailer.is_enabled():
            return account_page(
                message="Email saved. Email sending is not enabled yet, so "
                "verification, password reset by email, and email alerts "
                "stay off until it is."
            )
        fresh = store.get_user_by_id(db_path, user["id"])
        if send_verification_email(db_path, fresh):
            return account_page(
                message="Email saved. A verification link was sent to it; "
                "it works once and expires in 30 minutes."
            )
        return account_page(
            message="Email saved, but the verification email could not be "
            "sent right now. Use the resend button in a little while."
        )

    @app.route("/account/email/resend-verification", methods=["POST"])
    @login_required
    def account_email_resend():
        user = store.get_user_by_id(db_path, session["user_id"])
        if not user.get("email"):
            return account_page("Add an email address first.", status=400)
        if user.get("email_verified_at"):
            return account_page(message="Your email is already verified.")
        if not mailer.is_enabled():
            return account_page(
                "Email sending is not enabled yet, so no verification "
                "email can be sent.",
                status=400,
            )
        if send_verification_email(db_path, user):
            return account_page(
                message="A new verification link was sent. Earlier links "
                "no longer work."
            )
        return account_page(
            "Too many verification emails this hour, or sending failed. "
            "Try again later.",
            status=429,
        )

    @app.route("/verify-email/<token>", methods=["GET", "POST"])
    def verify_email(token):
        # GET only shows a confirm button: mail scanners prefetch links
        # and must not burn the single-use token. POST consumes it.
        if request.method == "GET":
            live = store.peek_email_token(db_path, token, "verify")
            return render_template(
                "email.html",
                mode="verify_confirm" if live else "message",
                title="Verify your email",
                message=None
                if live
                else "This verification link is invalid, expired, or already used.",
                token=token,
            )
        row = store.consume_email_token(db_path, token, "verify")
        verified = bool(
            row and store.mark_email_verified(db_path, row["user_id"], row["email"])
        )
        return render_template(
            "email.html",
            mode="message",
            title="Verify your email",
            message="Your email is verified. Password reset by email and "
            "email alerts can now use it."
            if verified
            else "This verification link is invalid, expired, or already used.",
            token=None,
        )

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
