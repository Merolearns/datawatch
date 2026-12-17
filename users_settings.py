"""Users, dataset settings, and ingest replay storage (track FO).

Leaf module extracted from store.py; store re-exports every name here
so existing callers are unchanged. Patch this module for internal
calls.
"""

import json
import secrets
import sqlite3
import unicodedata
from datetime import timedelta
from urllib.parse import urlsplit

import audit as _audit_module
import datasets as _datasets_module
import dbconn
import timeutil

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso
_audit = _audit_module._audit
_personal_workspace_id = _datasets_module._personal_workspace_id
_account_run_count = _datasets_module._account_run_count
_source_bytes = _datasets_module._source_bytes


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

def set_retention(db_path, dataset_id, user_id, max_runs=None, days=None) -> bool:
    """Store at most one of max_runs / days (both None keeps every run)."""
    if max_runs is not None and days is not None:
        raise ValueError("choose one retention rule")
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE datasets SET retention_max_runs = ?, retention_days = ?"
            " WHERE id = ? AND user_id = ?",
            (max_runs, days, dataset_id, user_id),
        )
        return cur.rowcount > 0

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

SETTINGS_FIELDS = (
    "source_url",
    "source_header_name",
    "source_header_value",
    "source_header_host",
    "webhook_url",
    "freshness_time",
    "freshness_utc_offset_minutes",
    "row_count_change_pct",
    "email_alerts",
    "expected_interval_days",
)

def get_dataset_settings(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM dataset_settings WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
    result = {field: None for field in SETTINGS_FIELDS}
    result["email_alerts"] = 0
    if row:
        result.update({field: row[field] for field in SETTINGS_FIELDS})
    result["email_alerts"] = 1 if result["email_alerts"] else 0
    return result

def upsert_dataset_settings(db_path, dataset_id, settings):
    values = [settings.get(field) for field in SETTINGS_FIELDS]
    # Partial settings dicts are valid callers; email_alerts is NOT NULL.
    values[SETTINGS_FIELDS.index("email_alerts")] = (
        1 if settings.get("email_alerts") else 0
    )
    with _connect(db_path) as conn:
        conn.execute(
            f"""
            INSERT INTO dataset_settings (dataset_id, {", ".join(SETTINGS_FIELDS)}, updated_at)
            VALUES (?, {", ".join("?" for _ in SETTINGS_FIELDS)}, ?)
            ON CONFLICT(dataset_id) DO UPDATE SET
                {", ".join(f"{f} = excluded.{f}" for f in SETTINGS_FIELDS)},
                updated_at = excluded.updated_at
            """,
            (dataset_id, *values, _utc_now()),
        )

def list_freshness_settings(db_path):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.dataset_id, s.freshness_time, s.freshness_utc_offset_minutes,
                   d.name, d.created_at
            FROM dataset_settings s JOIN datasets d ON d.id = s.dataset_id
            WHERE s.freshness_time IS NOT NULL
              AND d.archived_at IS NULL
            """
        ).fetchall()
        return [dict(row) for row in rows]

def usage_counts(db_path, user_id, now=None):
    now = now or timeutil.utc_now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with _connect(db_path) as conn:

        def count(sql, *params):
            return conn.execute(sql, (user_id, *params)).fetchone()[0]

        return {
            "datasets": count("SELECT COUNT(*) FROM datasets WHERE user_id = ?"),
            "recurring_contracts": count(
                "SELECT COUNT(*) FROM datasets d JOIN schedules s"
                " ON s.dataset_id = d.id WHERE d.user_id = ? AND s.enabled = 1"
            ),
            "runs_this_month": count(
                "SELECT COUNT(*) FROM runs r JOIN datasets d ON d.id = r.dataset_id"
                " WHERE d.user_id = ? AND r.created_at >= ?",
                month_start.isoformat(),
            ),
            "active_api_keys": count(
                "SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND revoked_at IS NULL"
            ),
            "active_share_links": count(
                "SELECT COUNT(*) FROM share_links l JOIN runs r ON r.id = l.run_id"
                " JOIN datasets d ON d.id = r.dataset_id WHERE d.user_id = ?"
                " AND l.revoked_at IS NULL AND l.expires_at > ?",
                now.isoformat(),
            ),
            "runs_total": _account_run_count(conn, user_id),
            "source_bytes": sum(_source_bytes(conn, user_id)),
            "quota_datasets": _datasets_module.MAX_DATASETS_PER_ACCOUNT,
            "quota_runs": _datasets_module.MAX_RUNS_PER_ACCOUNT,
            "quota_source_bytes": _datasets_module.MAX_SOURCE_BYTES_PER_ACCOUNT,
        }

def get_ingest_replay(db_path, scope):
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM ingest_idempotency WHERE expires_at <= ?", (now,))
        row = conn.execute(
            "SELECT response_json, payload_hash FROM ingest_idempotency"
            " WHERE user_id = ? AND dataset_id = ? AND request_key = ?",
            scope,
        ).fetchone()
    return (row["payload_hash"], json.loads(row["response_json"])) if row else None

def save_ingest_replay(conn, scope, run_id, response, payload_hash):
    expires = (timeutil.utc_now() + timedelta(days=7)).isoformat()
    conn.execute(
        "INSERT INTO ingest_idempotency"
        " (user_id, dataset_id, request_key, run_id, response_json, expires_at, payload_hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*scope, run_id, json.dumps(response), expires, payload_hash),
    )

def source_url_host(url):
    """Lowercased hostname of a source URL, or None."""
    if not url:
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None

def bound_source_header(settings):
    """(name, value) to send for settings, or None.

    The header is sent only when it is bound to the host of the
    current source URL. An unbound header (saved before any source
    URL, or left over from a host change) is never sent."""
    name = settings.get("source_header_name")
    value = settings.get("source_header_value")
    bound_host = settings.get("source_header_host")
    if not name or not value or not bound_host:
        return None
    if bound_host != source_url_host(settings.get("source_url")):
        return None
    return (name, value)
