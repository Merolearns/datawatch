"""Email token lifecycle: hashed single-use verification and reset tokens.

Extracted from email_tokens.py (track UH); email_tokens re-exports
every name here so existing callers (webhook_email_tags and store
included) are unchanged, and identity holds at every hop. This
module is canonical for patching the constants and functions
below; rebinding email_tokens.<name>, webhook_email_tags.<name>,
or store.<name> does not affect calls inside this module. The
helper bindings _connect and _token_key are likewise canonical
here: patching email_tokens._token_key (a retained surface
binding) does not govern these bodies. Tokens are stored only
as hashes, are single-use, and live for
EMAIL_TOKEN_TTL_SECONDS; the raw token never appears in this
module's storage, logs, or return values. The functions below
pickle under this module's path, which did not exist before the
split; old-path pickles resolve through the email_tokens
re-export, but new-path pickles would not unpickle on a
pre-split rollback build (no application module uses pickle at
runtime, so no persisted function pickles are known to exist).
"""

from datetime import timedelta

import dbconn
import secret_tokens as _secret_tokens_module
import timeutil

_connect = dbconn.connect
_token_key = _secret_tokens_module._token_key

EMAIL_TOKEN_TTL_SECONDS = 30 * 60
EMAIL_TOKEN_MAX_PER_HOUR = 5


def create_email_token(db_path, user_id, purpose, email, raw_token, now=None) -> bool:
    """Store a hashed single-use token. Returns False when the per-user,
    per-purpose hourly cap is hit, so token mail cannot be used to spam
    an inbox. Issuing a token invalidates earlier unused ones for the
    same purpose, so only the newest link works."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM email_tokens WHERE expires_at <= ?"
            " OR (used_at IS NOT NULL AND used_at <= ?)",
            (
                (now - timedelta(days=1)).isoformat(),
                (now - timedelta(days=1)).isoformat(),
            ),
        )
        recent = conn.execute(
            "SELECT COUNT(*) FROM email_tokens WHERE user_id = ?"
            " AND purpose = ? AND created_at > ?",
            (user_id, purpose, (now - timedelta(hours=1)).isoformat()),
        ).fetchone()[0]
        if recent >= EMAIL_TOKEN_MAX_PER_HOUR:
            return False
        conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE user_id = ?"
            " AND purpose = ? AND used_at IS NULL",
            (now.isoformat(), user_id, purpose),
        )
        conn.execute(
            "INSERT INTO email_tokens (user_id, purpose, email, token_hash,"
            " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                purpose,
                email,
                _token_key(raw_token),
                now.isoformat(),
                (now + timedelta(seconds=EMAIL_TOKEN_TTL_SECONDS)).isoformat(),
            ),
        )
        return True


def peek_email_token(db_path, raw_token, purpose, now=None):
    """The live token row for display, without consuming it. Link
    scanners that prefetch GET requests must not burn the token; only
    the confirming POST consumes it."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, user_id, purpose, email, expires_at FROM email_tokens"
            " WHERE token_hash = ? AND purpose = ? AND used_at IS NULL"
            " AND expires_at > ?",
            (_token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def consume_email_token(db_path, raw_token, purpose, now=None):
    """Atomically mark the token used and return its row, or None when
    it is unknown, expired, already used, or for another purpose."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE token_hash = ?"
            " AND purpose = ? AND used_at IS NULL AND expires_at > ?"
            " RETURNING id, user_id, purpose, email",
            (now.isoformat(), _token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def invalidate_email_tokens(db_path, user_id, purpose=None) -> None:
    with _connect(db_path) as conn:
        if purpose:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ? AND purpose = ?",
                (user_id, purpose),
            )
        else:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ?", (user_id,)
            )
