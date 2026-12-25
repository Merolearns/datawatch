"""Account and legal routes extracted from trust.py (track HE).

register(app, db_path, login_required, confirm_limiter) adds the account
password/delete/email, email verification, password reset, and legal page
routes with their original endpoints; the account export route is added by
trust_account_export_routes.register at its original position. Patch names
in this module, not trust, for tests.
"""

import time

from flask import redirect, render_template, request, session, url_for

import auth
import recurring
import store
import trust_account_export_routes
import trust_email_routes

# Account email/reset routes live in trust_email_routes (track KB);
# re-exported register function for existing callers. Patch
# trust_email_routes names.
register_email_routes = trust_email_routes.register

# Account export route lives in trust_account_export_routes (track SS);
# re-exported register function for existing callers. Patch
# trust_account_export_routes names.
register_account_export_routes = trust_account_export_routes.register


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

    trust_account_export_routes.register(app, db_path, login_required)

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

    trust_email_routes.register(
        app, db_path, login_required, account_page, confirm_password
    )

    @app.route("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.route("/terms")
    def terms():
        return render_template("terms.html")
