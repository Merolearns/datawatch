"""Audit log writer (track EI store split).

Leaf module: imports nothing from the app except timeutil, so store and
extracted store slices can both write audit rows without a cycle.
store re-exports these as _audit and _ensure_audit_table.
"""

import json

import timeutil


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


def _audit(
    conn,
    event_type,
    summary,
    actor_user_id=None,
    workspace_id=None,
    dataset_id=None,
    **metadata,
):
    # Callers pass IDs, version numbers, counts, and booleans only: never
    # names, filenames, patterns, values, or credentials.
    conn.execute(
        "INSERT INTO audit_log (actor_user_id, workspace_id, dataset_id, event_type,"
        " summary, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            actor_user_id,
            workspace_id,
            dataset_id,
            event_type,
            summary,
            json.dumps(metadata, sort_keys=True),
            _utc_now(),
        ),
    )


def _ensure_audit_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audit_log ("
        "id INTEGER PRIMARY KEY, "
        "actor_user_id INTEGER, "
        "workspace_id INTEGER, "
        "dataset_id INTEGER, "
        "event_type TEXT NOT NULL, "
        "summary TEXT NOT NULL, "
        "metadata_json TEXT NOT NULL, "
        "created_at TEXT NOT NULL)")
