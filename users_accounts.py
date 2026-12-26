"""User account storage (track UC).

Leaf module extracted from users_settings.py; users_settings re-exports
every name here so existing callers are unchanged, and store binds the
same objects through users_settings. Identity holds at every hop in a
plain process: this module's functions are the ones users_settings and
store expose. (The test harness wraps store.create_user with the beta
acceptance gate, so under pytest that one store attribute is the
wrapper rather than the function itself.)

Patch this module for the account function bodies. Patching a name on
users_settings or on store replaces only that facade binding and does
not rebind this module. The collaborators below are bound here from
their canonical homes at import time, the identical objects
users_settings binds; the governing patch sites for them are this
module's own bindings (users_accounts._connect, ._utc_now, ._audit,
._personal_workspace_id). Patching a canonical home (dbconn.connect,
timeutil.utc_now_iso, audit._audit, datasets._personal_workspace_id)
after import does not rebind this module, the same capture semantics
the bodies had when they lived in users_settings, where the governing
sites were the users_settings bindings. One change from the move:
patching the users_settings bindings no longer governs these bodies;
patch the bindings here instead.

The moved functions pickle under this module's path, which did not
exist before this extraction; old-path pickles naming users_settings
resolve through its re-export. No application module uses pickle at
runtime.
"""

import secrets
import sqlite3
import unicodedata

import audit as _audit_module
import datasets as _datasets_module
import dbconn
import timeutil

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso
_audit = _audit_module._audit
_personal_workspace_id = _datasets_module._personal_workspace_id


def normalize_identity(value: str) -> str:
    """Canonical form for a username used as an identity key (gate #20).

    NFKC folds compatibility variants (fullwidth, ligatures, modifier
    capitals such as 'ᴮᴵᴳᴮᴵᴿᴰ') to their plain form; casefold folds case.
    Stored usernames are always in this form, so the UNIQUE constraint on
    users.username enforces uniqueness on the normalized form. Idempotent:
    normalizing an already-normalized value is a no-op.
    """
    return unicodedata.normalize("NFKC", (value or "").strip()).casefold()

def create_user(db_path, username, password_hash, email=None) -> int:
    """Gate #20: the username is stored in normalized form (NFKC + casefold),
    so a confusable variant of an existing username collides here and is
    rejected as taken instead of becoming a second account. Email is
    optional and stored unverified; one address maps to one account so a
    password-reset request can never be ambiguous."""
    username = normalize_identity(username)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if email and conn.execute(
            "SELECT 1 FROM users WHERE email = ?", (email,)
        ).fetchone():
            raise ValueError("email already in use")
        try:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, created_at, session_epoch, email)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, password_hash, _utc_now(), secrets.token_hex(32), email),
            )
        except sqlite3.IntegrityError:
            raise ValueError("username taken")
        _personal_workspace_id(conn, cur.lastrowid)
        return cur.lastrowid

def get_user(db_path, username):
    username = normalize_identity(username)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version, session_epoch, measurement_source, is_admin, email, email_verified_at, timezone"
            " FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        return dict(row) if row else None

def get_user_by_id(db_path, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version, session_epoch, measurement_source, is_admin, email, email_verified_at, timezone"
            " FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None

def update_password_hash(db_path, user_id, new_hash) -> None:
    """Replace the stored hash without touching sessions. Used for
    transparent rehash-on-login when the PBKDF2 iteration count has
    been raised since the hash was made."""
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (new_hash, user_id),
        )

def change_password(db_path, user_id, new_hash) -> int:
    """Store the new hash and bump session_version so every other session
    is rejected. Returns the new session_version."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1"
            " WHERE id = ? RETURNING session_version",
            (new_hash, user_id),
        ).fetchone()
        _audit(conn, "account_password_changed", "Password changed", user_id)
        return row[0]

def get_personal_workspace(db_path, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, name, created_at FROM workspaces WHERE owner_user_id = ?"
            " ORDER BY id LIMIT 1",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
