"""Account email, verification tokens, and alert email claims.

Extracted from webhook_email_tags.py (track IL);
webhook_email_tags re-exports every name here so existing
callers (store included) are unchanged. This module is
canonical for patching the constants and functions below;
rebinding webhook_email_tags.<name> or store.<name> does not
affect calls inside this module.
"""

from datetime import timedelta

import audit as _audit_module
import dbconn
import secret_tokens as _secret_tokens_module
import timeutil

_utc_now = timeutil.utc_now_iso
_connect = dbconn.connect
_audit = _audit_module._audit
_add_column_if_missing = dbconn.add_column_if_missing
_token_key = _secret_tokens_module._token_key


# --- Email plumbing: optional address, verification, reset (track D) ---
#
# The address is optional and unverified until the owner proves control
# through a hashed, single-use, 30-minute token. Verification is
# value-locked: only password reset by email, email alerts, and any
# future email-in require it; nothing else is gated. Sending itself
# lives in mailer.py and stays off until a real transport is configured.

EMAIL_TOKEN_TTL_SECONDS = 30 * 60
EMAIL_TOKEN_MAX_PER_HOUR = 5


def _init_email(conn):
    _add_column_if_missing(conn, "users", "email", "TEXT")
    _add_column_if_missing(conn, "users", "email_verified_at", "TEXT")
    _add_column_if_missing(
        conn, "dataset_settings", "email_alerts", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(conn, "alerts", "email_claimed_at", "TEXT")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS email_tokens (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            purpose TEXT NOT NULL,
            email TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_email_tokens_user_purpose
            ON email_tokens (user_id, purpose, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email
            ON users (email) WHERE email IS NOT NULL;
        """
    )


def get_user_by_email(db_path, email):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version,"
            " session_epoch, measurement_source, is_admin, email,"
            " email_verified_at, timezone FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        return dict(row) if row else None


def set_user_email(db_path, user_id, email) -> None:
    """Set, change, or clear (email=None) the account address.

    Any change resets verification and invalidates outstanding tokens,
    so a token mailed to the old address can never verify or reset
    against the new one. Raises ValueError when another account holds
    the address.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if email and conn.execute(
            "SELECT 1 FROM users WHERE email = ? AND id != ?", (email, user_id)
        ).fetchone():
            raise ValueError("email already in use")
        conn.execute(
            "UPDATE users SET email = ?, email_verified_at = NULL WHERE id = ?",
            (email, user_id),
        )
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        _audit(
            conn,
            "account_email_changed",
            "Account email changed",
            user_id,
            email_set=bool(email),
        )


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


def mark_email_verified(db_path, user_id, email) -> bool:
    """Verify only if the address is still the one the token was mailed
    to. Returns False when the address changed in the meantime."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE users SET email_verified_at = ? WHERE id = ? AND email = ?",
            (_utc_now(), user_id, email),
        )
        if cur.rowcount:
            _audit(conn, "account_email_verified", "Account email verified", user_id)
        return cur.rowcount > 0


def claim_alert_email(db_path, alert_id) -> bool:
    """Claim the one email attempt for an alert. Exactly one caller
    wins, so re-dispatch can never send a duplicate; a failed send is
    best effort and is not retried, matching webhook delivery."""
    if not alert_id:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE alerts SET email_claimed_at = ?"
            " WHERE id = ? AND email_claimed_at IS NULL",
            (_utc_now(), alert_id),
        )
        return cur.rowcount > 0


def release_alert_email(db_path, alert_id) -> None:
    """Undo a claim when the send never got queued, so a later dispatch
    can retry instead of the alert losing its one attempt to a full
    queue."""
    if not alert_id:
        return
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE alerts SET email_claimed_at = NULL WHERE id = ?",
            (alert_id,),
        )


def get_alert_email_target(db_path, dataset_id):
    """The verified owner address for email alerts, or None unless the
    dataset opted in and the owner verified an address."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT u.email FROM datasets d"
            " JOIN users u ON u.id = d.user_id"
            " JOIN dataset_settings s ON s.dataset_id = d.id"
            " WHERE d.id = ? AND s.email_alerts = 1"
            " AND u.email IS NOT NULL AND u.email_verified_at IS NOT NULL",
            (dataset_id,),
        ).fetchone()
        return row["email"] if row else None
