"""Security audit events and audit log reads (track IN store split).

Leaf module: imports audit helpers and dbconn only, never store, so
store can re-export these names without a cycle. Patch audit_events
for internal calls; rebinding store.audit_security_event or
store.list_audit_log does not affect leaf-internal behavior.
"""

import json

import audit as _audit_module
import dbconn

_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table
_connect = dbconn.connect


def audit_security_event(db_path, actor_user_id, event_type, surface):
    """Audit a refused or injection-shaped attempt (track EB).

    Surface name only: never the payload, object id, path, or any
    secret, so the record cannot confirm what exists or leak what
    was sent. Repeats inside 15 minutes aggregate into a count on
    the one entry, so enumeration after a first probe stays
    visible without flooding the log. A global hourly cap bounds
    Sybil-account flooding.
    """
    if not actor_user_id:
        return
    surface = "".join(
        c for c in str(surface) if c.isalnum() or c in "._-")[:80]
    if not surface:
        return
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        recent = conn.execute(
            "SELECT id, metadata_json FROM audit_log "
            "WHERE actor_user_id = ? AND event_type = ? "
            "AND created_at >= datetime('now', '-15 minutes') "
            "ORDER BY id DESC LIMIT 20",
            (actor_user_id, event_type),
        ).fetchall()
        for row in recent:
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except ValueError:
                continue
            if meta.get("surface") == surface:
                meta["count"] = int(meta.get("count", 1)) + 1
                conn.execute(
                    "UPDATE audit_log SET metadata_json = ? "
                    "WHERE id = ?",
                    (json.dumps(meta, sort_keys=True), row["id"]))
                return
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_log "
            "WHERE event_type IN ('refused_object_access', "
            "'injection_shaped_input') "
            "AND created_at >= datetime('now', '-1 hour')"
        ).fetchone()["n"]
        if total >= 1000:
            return
        _audit(conn, event_type,
               "Security attempt refused or flagged",
               actor_user_id=actor_user_id, surface=surface, count=1)


def list_audit_log(db_path, actor_user_id=None, dataset_id=None, event_type=None):
    """Audit rows, oldest first, optionally filtered. Not exposed in the UI."""
    clauses, params = [], []
    for column, value in (
        ("actor_user_id", actor_user_id),
        ("dataset_id", dataset_id),
        ("event_type", event_type),
    ):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_log{where} ORDER BY id", params
        ).fetchall()
    result = []
    for row in rows:
        entry = dict(row)
        entry["metadata"] = json.loads(entry.pop("metadata_json"))
        result.append(entry)
    return result
