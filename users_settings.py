"""Users, dataset settings, and ingest replay storage (track FO).

Leaf module extracted from store.py; store re-exports every name here
so existing callers are unchanged. Patch this module for internal
calls. The user account functions (normalize_identity, create_user,
get_user, get_user_by_id, update_password_hash, change_password,
get_personal_workspace) live in users_accounts (track UC) and are
re-exported below; patch users_accounts for those bodies. Patching one
of those names here replaces only this re-export binding. The account
bodies read their collaborators through the users_accounts bindings,
so patching _connect, _utc_now, _audit, or _personal_workspace_id here
no longer governs them (it did while they were resident). Of those
bindings, _connect and _utc_now still govern the functions that remain
in this module; _audit and _personal_workspace_id are kept here only
as the same objects users_accounts binds, with no remaining use in
this module.
"""

import json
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

import users_accounts as _users_accounts_module

normalize_identity = _users_accounts_module.normalize_identity
create_user = _users_accounts_module.create_user
get_user = _users_accounts_module.get_user
get_user_by_id = _users_accounts_module.get_user_by_id
update_password_hash = _users_accounts_module.update_password_hash
change_password = _users_accounts_module.change_password
get_personal_workspace = _users_accounts_module.get_personal_workspace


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


import dataset_settings as _dataset_settings_module

SETTINGS_FIELDS = _dataset_settings_module.SETTINGS_FIELDS
get_dataset_settings = _dataset_settings_module.get_dataset_settings
upsert_dataset_settings = _dataset_settings_module.upsert_dataset_settings
list_freshness_settings = _dataset_settings_module.list_freshness_settings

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
