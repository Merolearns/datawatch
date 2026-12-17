"""API keys and share links storage (track FM).

Extracted verbatim from store.py; store re-exports every name here so
existing callers are unchanged. This leaf never imports store.
"""

from datetime import datetime

import acks as _acks_module
import dbconn
import events
import secret_tokens as _secret_tokens_module
import timeutil

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso
_token_key = _secret_tokens_module._token_key
_is_sample_contract_json = _acks_module._is_sample_contract_json


def create_api_key(db_path, user_id, name, raw_key, max_active=10):
    """Store only the key's hash. Returns the id, or None at the active cap."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND revoked_at IS NULL",
            (user_id,),
        ).fetchone()[0]
        if active >= max_active:
            return None
        cur = conn.execute(
            "INSERT INTO api_keys (user_id, name, key_hash, key_prefix, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, name, _token_key(raw_key), raw_key[:12], _utc_now()),
        )
        return cur.lastrowid


def list_api_keys(db_path, user_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, name, key_prefix, created_at, last_used_at, revoked_at"
            " FROM api_keys WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def revoke_api_key(db_path, key_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, ?)"
            " WHERE id = ? AND user_id = ?",
            (_utc_now(), key_id, user_id),
        )
        return cur.rowcount > 0


def authenticate_api_key(db_path, raw_key):
    """Returns {id, user_id} for a live key, else None. Revoked never match."""
    if not raw_key:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, user_id FROM api_keys"
            " WHERE key_hash = ? AND revoked_at IS NULL",
            (_token_key(raw_key),),
        ).fetchone()
        return dict(row) if row else None


def touch_api_key(db_path, key_id):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE api_keys SET last_used_at = ? WHERE id = ?", (_utc_now(), key_id)
        )


def create_share_link(db_path, run_id, raw_token, expires_at) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO share_links (run_id, token_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (run_id, _token_key(raw_token), _utc_now(), expires_at),
        )
        with events.isolated(conn):
            row = conn.execute(
                "SELECT r.dataset_id, d.contract_json FROM runs r"
                " JOIN datasets d ON d.id = r.dataset_id WHERE r.id=?",
                (run_id,),
            ).fetchone()
            if row and not _is_sample_contract_json(row["contract_json"]):
                days = round(
                    (
                        datetime.fromisoformat(expires_at)
                        - datetime.fromisoformat(_utc_now())
                    ).total_seconds()
                    / 86400
                )
                events.record(
                    conn,
                    "share_link_created",
                    {"expiry_days": str(days) if days in (1, 7, 30, 90) else "other"},
                    dataset_id=row[0],
                )
        return cur.lastrowid


def list_share_links(db_path, run_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, run_id, created_at, expires_at, revoked_at, last_opened_at,"
            " open_count FROM share_links WHERE run_id = ? ORDER BY id DESC",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def revoke_share_link(db_path, link_id, run_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE share_links SET revoked_at = COALESCE(revoked_at, ?)
            WHERE id = ? AND run_id = ? AND run_id IN (
                SELECT r.id FROM runs r JOIN datasets d ON d.id = r.dataset_id
                WHERE d.user_id = ?
            )
            """,
            (_utc_now(), link_id, run_id, user_id),
        )
        return cur.rowcount > 0


def get_active_share_link(db_path, raw_token, now_iso=None):
    """The link for a token if it is neither revoked nor expired, else None."""
    if not raw_token:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, run_id, expires_at FROM share_links"
            " WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?",
            (_token_key(raw_token), now_iso or _utc_now()),
        ).fetchone()
        return dict(row) if row else None


def record_share_open(db_path, link_id):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT s.open_count,r.dataset_id,d.user_id,d.contract_json"
            " FROM share_links s JOIN runs r ON r.id=s.run_id"
            " JOIN datasets d ON d.id=r.dataset_id"
            " WHERE s.id=? AND s.revoked_at IS NULL AND s.expires_at>?",
            (link_id, _utc_now()),
        ).fetchone()
        if row is None:
            return
        viewer = events.context.get().get("viewer_user_id")
        if not _is_sample_contract_json(row["contract_json"]):
            with events.isolated(conn):
                events.record(
                    conn,
                    "share_link_opened",
                    {
                        "open_kind": "first" if row["open_count"] == 0 else "repeat",
                        "viewer_kind": "owner"
                        if viewer == row["user_id"]
                        else "non_owner",
                    },
                    dataset_id=row["dataset_id"],
                )
        conn.execute(
            "UPDATE share_links SET open_count = open_count + 1, last_opened_at = ?"
            " WHERE id = ?",
            (_utc_now(), link_id),
        )
