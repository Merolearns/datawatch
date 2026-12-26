"""Account email and verification routes (track KB).

register(app, db_path, login_required, account_page, confirm_password)
adds the account email and email verification routes with their
original endpoints, then registers the password reset routes from
trust_reset_routes at the exact position they were defined inline
before track TB. Patch names in this module, not
trust_account_routes, for tests; patch trust_reset_routes for the
reset bodies.
"""

from flask import render_template, request, session

import mailer
import store
import trust_reset_routes
from trust_helpers import send_verification_email

register_reset_routes = trust_reset_routes.register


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

    trust_reset_routes.register(app, db_path)
