"""Session stamping/validation and account email senders.

Extracted verbatim from trust.py (track GW). trust re-exports every
name here identically, so existing callers are unchanged. Patch
targets for these helpers live in this module (trust_helpers), not
in trust.
"""

import secrets

from flask import request, session

import mailer
import store

SESSION_USER_KEYS = ("user_id", "username", "session_version", "user_created_at", "session_epoch")


def stamp_session(user):
    """Bind the login to the account and its current password generation."""
    session["session_version"] = user["session_version"]
    session["user_created_at"] = user["created_at"]
    session["session_epoch"] = user["session_epoch"]


def validate_session(db_path):
    def _check():
        # Static assets and the health check never read the session;
        # skip the per-request user lookup for them.
        if request.endpoint in ("static", "healthz", "favicon"):
            return
        user_id = session.get("user_id")
        if not user_id:
            return
        user = store.get_user_by_id(db_path, user_id)
        if (
            user is None
            or not user["session_epoch"]
            or session.get("session_epoch") != user["session_epoch"]
            or session.get("session_version") != user["session_version"]
            or session.get("user_created_at") != user["created_at"]
        ):
            # Other keys (a pending checker token, rate-limit times) survive.
            for key in SESSION_USER_KEYS:
                session.pop(key, None)
            # Tell the login page why, so a forced sign-out
            # does not read as a breakage or a break-in.
            session["session_invalidated"] = True

    return _check


def _parse_bounded_int(raw, low, high):
    try:
        value = int((raw or "").strip())
    except ValueError:
        return None
    return value if low <= value <= high else None



def send_verification_email(db_path, user):
    """Queue a verification link. Returns True only when a token was
    issued and the mail was accepted for delivery. No-ops (False) when
    email is not enabled, no address is set, or it is already verified,
    so callers can never claim a send that did not happen."""
    if (
        not mailer.is_enabled()
        or not user
        or not user.get("email")
        or user.get("email_verified_at")
    ):
        return False
    token = secrets.token_urlsafe(32)
    if not store.create_email_token(
        db_path, user["id"], "verify", user["email"], token
    ):
        return False
    link = f"{mailer.configured_origin()}/verify-email/{token}"
    return mailer.dispatch(
        user["email"],
        "Verify your DataWatch email",
        "Confirm this email address for your DataWatch account:\n\n"
        f"{link}\n\n"
        "The link works once and expires in 30 minutes. Verification is "
        "needed for password reset by email and email alerts.\n\n"
        "If you did not add this address, ignore this message.",
        kind="verify",
    )


def send_reset_email(db_path, user):
    """Queue a password-reset link to a verified address only."""
    if (
        not mailer.is_enabled()
        or not user
        or not user.get("email")
        or not user.get("email_verified_at")
    ):
        return False
    token = secrets.token_urlsafe(32)
    if not store.create_email_token(
        db_path, user["id"], "reset", user["email"], token
    ):
        return False
    link = f"{mailer.configured_origin()}/password-reset/{token}"
    return mailer.dispatch(
        user["email"],
        "Reset your DataWatch password",
        "Reset the password for your DataWatch account:\n\n"
        f"{link}\n\n"
        "The link works once and expires in 30 minutes. Resetting signs "
        "out every signed-in session.\n\n"
        "If you did not ask for this, ignore this message. Your password "
        "stays unchanged.",
        kind="reset",
    )
