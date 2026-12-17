"""Shared route helpers (track EZ).

The create-token helpers and the measurement emit sink were
duplicated across app.py, ack_routes.py, and builder_routes.py
after the EW and EX route extractions. They live here once,
reading config through current_app and the session the same way
every copy did, so behavior is unchanged.
"""

from flask import current_app, session

import events
import store


def measurement_emit(event_type, properties, **ids):
    try:
        ids.setdefault("user_id", session.get("user_id"))
        with events.connect(current_app.config["DB_PATH"]) as conn:
            events.record(conn, event_type, properties, **ids)
    except Exception as exc:  # noqa: BLE001 - deliberate: measurement must never break a request
        current_app.logger.warning(
            "measurement failure: %s", type(exc).__name__)



def token_epoch():
    # Folding the session version in means a password
    # change, which bumps it, invalidates every unclaimed
    # token issued before the change.
    return (
        f"{session.get('session_epoch', '')}:"
        f"{session.get('session_version', 0)}"
    )

def secret_ring_kwargs():
    # Live cutoff (track BP): past fourteen days the
    # previous secret stops verifying in this running
    # process too, not only at the next restart.
    return {
        "previous_secret":
            store.previous_secret_for_verification(
                current_app.config["DB_PATH"],
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS", ""),
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_SINCE", ""),
                override=current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE",
                    False),
                override_until=current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE_"
                    "UNTIL", ""),
                previous_key_id=current_app.config.get(
                    "SECRET_KEY_PREVIOUS_ID",
                    store.DEFAULT_PREVIOUS_KEY_ID)),
        "key_id": current_app.config.get(
            "SECRET_KEY_ID", store.DEFAULT_KEY_ID),
        "previous_key_id": current_app.config.get(
            "SECRET_KEY_PREVIOUS_ID",
            store.DEFAULT_PREVIOUS_KEY_ID),
    }

def issue_create_token():
    return store.issue_create_token(
        current_app.config["SECRET_KEY"], session["user_id"],
        epoch=token_epoch(),
        key_id=current_app.config.get(
            "SECRET_KEY_ID", store.DEFAULT_KEY_ID))

def valid_create_token(token):
    return store.valid_create_token(
        current_app.config["SECRET_KEY"], session["user_id"], token,
        epoch=token_epoch(), **secret_ring_kwargs())

def stale_legit_create_token(raw):
    """True when the token was genuinely issued to this
    account but under an older password generation (or
    before epoch binding existed). Such a stale tab is
    legitimate use, not an attack: it creates without
    duplicate protection and never counts toward the
    invalid-token limit."""
    secret = current_app.config["SECRET_KEY"]
    user_id = session["user_id"]
    if store.valid_create_token(
            secret, user_id, raw,
            **secret_ring_kwargs()):
        return True
    epoch = session.get("session_epoch", "")
    current = session.get("session_version", 0)
    if not isinstance(current, int):
        return False
    for version in range(current - 1,
                         max(-1, current - 11), -1):
        if store.valid_create_token(
                secret, user_id, raw,
                epoch=f"{epoch}:{version}",
                **secret_ring_kwargs()):
            return True
    return False

def resolve_create_token(raw):
    """(token, refused, unverified) for a submitted token.

    A missing token keeps the old fail-open behavior for
    cached forms. A valid token passes. A token that
    already created a dataset still passes, so replays
    survive a password change. A genuinely issued but
    stale token creates without protection and is flagged
    unverified so the landing page can say the form was
    out of date. Anything else present but invalid or
    unsigned is logged without its value and counted per
    account; past the limit the caller refuses plainly
    instead of creating."""
    if not raw:
        return "", False, False
    valid = valid_create_token(raw)
    if valid:
        return valid, False, False
    if store.create_token_claimed(
            current_app.config["DB_PATH"], session["user_id"], raw):
        return raw, False, False
    if stale_legit_create_token(raw):
        current_app.logger.info(
            "event=stale_epoch_create_token user_id=%s",
            session["user_id"])
        return "", False, True
    count = store.record_invalid_create_token(
        current_app.config["DB_PATH"], session["user_id"])
    current_app.logger.warning(
        "event=invalid_create_token user_id=%s count=%s",
        session["user_id"], count)
    return "", count > store.INVALID_CREATE_TOKEN_LIMIT, True

