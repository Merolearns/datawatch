"""Account and legal routes extracted from trust.py (track HE).

register(app, db_path, login_required, confirm_limiter) adds the account
password/export/delete/email, email verification, password reset, and
legal page routes with their original endpoints. Patch names in this
module, not trust, for tests.
"""

import json
import threading
import time
from collections import deque

from flask import Response, redirect, render_template, request, session, url_for

import auth
import mailer
import recurring
import store
from trust_helpers import send_reset_email, send_verification_email


def register(app, db_path, login_required, confirm_limiter):
    def account_page(error=None, message=None, status=200):
        # One account page for both tracks: recurring.render_account_page
        # supplies identity, usage, API keys, and no-store headers.
        return recurring.render_account_page(
            error=error, message=message, status=status
        )

    # GET /account itself is recurring.account; the POST routes below
    # render the same page through account_page.

    def confirm_password(user, password, wrong_message):
        """Check the current password under the per-user limiter. Returns an
        error response, or None once the password is proven correct."""
        if confirm_limiter.is_locked(user["id"]):
            return account_page(
                "Too many wrong password attempts. Try again in 15 minutes.",
                status=429,
            )
        if not auth.verify_password(password, user["password_hash"]):
            confirm_limiter.record_failure(user["id"])
            return account_page(wrong_message, status=400)
        confirm_limiter.reset(user["id"])
        return None

    @app.route("/account/password", methods=["POST"])
    @login_required
    def account_password():
        user = store.get_user_by_id(db_path, session["user_id"])
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        error = confirm_password(user, current, "Current password is wrong.")
        if error:
            return error
        if not auth.valid_new_password(new):
            return account_page(auth.NEW_PASSWORD_ERROR, status=400)
        if new != request.form.get("confirm_password", ""):
            return account_page("New passwords do not match.", status=400)
        if new == current:
            return account_page(
                "New password must be different from the current one.", status=400
            )
        session["session_version"] = store.change_password(
            db_path, user["id"], auth.hash_password(new)
        )
        return account_page(
            message="Password changed. Other signed-in sessions have been signed out."
        )

    @app.route("/account/guard-notice/dismiss", methods=["POST"])
    @login_required
    def guard_notice_dismiss():
        store.dismiss_guard_notice(db_path, session["user_id"])
        target = "/"
        referrer = request.referrer or ""
        if referrer:
            from urllib.parse import urlsplit

            parts = urlsplit(referrer)
            if parts.netloc == request.host and parts.path:
                target = parts.path
        return redirect(target)

    @app.route("/account/export")
    @login_required
    def account_export():
        # Optional date range (since/until, ISO date or datetime,
        # UTC, inclusive) and per-list page parameters such as
        # runs_page=2 or audit_log_page=3. Page 1 is the newest
        # page. Invalid values are a plain 400, never a silent
        # full export the owner did not ask for.
        import datetime as _dt

        def _bound(name, end_of_day):
            raw = (request.args.get(name) or "").strip()
            if not raw:
                return None, None
            try:
                if len(raw) == 10:
                    day = _dt.date.fromisoformat(raw)
                    moment = _dt.datetime(
                        day.year, day.month, day.day,
                        tzinfo=_dt.timezone.utc)
                    if end_of_day:
                        moment += _dt.timedelta(days=1)
                        moment -= _dt.timedelta(microseconds=1)
                else:
                    moment = _dt.datetime.fromisoformat(
                        raw.replace("Z", "+00:00"))
                    if moment.tzinfo is None:
                        moment = moment.replace(
                            tzinfo=_dt.timezone.utc)
            except ValueError:
                return None, (
                    f"The {name} date is not a valid date. "
                    "Use YYYY-MM-DD."
                )
            return moment.astimezone(
                _dt.timezone.utc).isoformat(), None

        since, error = _bound("since", False)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        until, error = _bound("until", True)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        if since and until and since > until:
            return Response(
                "The since date is after the until date.",
                status=400, mimetype="text/plain")
        allowed = {"since", "until", "dataset_id"} | {
            f"{name}_page" for name in store.EXPORT_PAGE_SIZES
        }
        unknown = sorted(set(request.args) - allowed)
        if unknown:
            return Response(
                "Unknown export parameter: " + unknown[0] + ".",
                status=400, mimetype="text/plain")
        dataset_id = None
        raw_dataset = (request.args.get("dataset_id") or "").strip()
        if raw_dataset:
            try:
                dataset_id = int(raw_dataset)
            except ValueError:
                dataset_id = 0
            owned = store.get_dataset(db_path, dataset_id) \
                if dataset_id > 0 else None
            if owned is None or \
                    owned["user_id"] != session["user_id"]:
                return Response(
                    "That dataset does not exist in your account.",
                    status=400, mimetype="text/plain")
        pages = {}
        for name in store.EXPORT_PAGE_SIZES:
            raw = request.args.get(f"{name}_page")
            if raw is None or raw.strip() == "":
                continue
            try:
                page = int(raw)
            except ValueError:
                page = 0
            if page < 1 or page > 100_000:
                return Response(
                    f"The {name}_page value must be a whole "
                    "number from 1.",
                    status=400, mimetype="text/plain")
            pages[name] = page
        data = store.export_account(
            db_path, session["user_id"],
            since=since, until=until, pages=pages,
            dataset_id=dataset_id)
        suffix = ""
        if since or until or pages or dataset_id:
            suffix = "-ranged"
        return Response(
            json.dumps(data, indent=2),
            mimetype="application/json",
            headers={
                "Content-Disposition": (
                    'attachment; filename="datawatch-export'
                    + suffix + '.json"'
                ),
                "Cache-Control": "no-store",
            },
        )

    @app.route("/account/delete", methods=["POST"])
    @login_required
    def account_delete():
        user = store.get_user_by_id(db_path, session["user_id"])
        if request.form.get("confirm") != "yes":
            return account_page(
                "Tick the box to confirm you want to delete your account.", status=400
            )
        error = confirm_password(
            user, request.form.get("password", ""), "Password is wrong. Nothing was deleted."
        )
        if error:
            return error
        store.delete_account(db_path, user["id"])
        token = session.get("pending_contract_token")
        if isinstance(token, str):
            # Discard the pending checker contract with the session.
            store.take_pending_contract(db_path, token, time.time())
        session.clear()
        return redirect(url_for("dashboard"))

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

    @app.route("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.route("/terms")
    def terms():
        return render_template("terms.html")
