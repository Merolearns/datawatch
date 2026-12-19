"""Warning allowed-value suggestions and one-click adds (track MA).

Extracted verbatim from contracts.py: the suggestions drawn from
warning-severity allowed-list violations on the latest run, and
the guarded one-click add that saves a new immutable contract
version. contracts re-exports both names so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_core, audit, dbconn, engine, timeutil, and
the standard library only.
"""

import json

import ack_core as _ack_core_module
import audit as _audit_module
import dbconn
import engine
import timeutil

_audit = _audit_module._audit
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso
_owned_dataset = _ack_core_module._owned_dataset


def warning_allowed_suggestions(db_path, dataset_id, contract, limit=20):
    """New allowed-list values seen as warnings on the latest run.

    Returns [{column, value, count}] for values that broke a
    warning-severity allowed list and are not in the current contract,
    so the owner can accept a legitimate new value in one click.
    Only the latest run counts; older runs may predate the contract.
    """
    columns = {
        column.get("name"): column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict)
    }
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id FROM runs WHERE dataset_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return []
        rows = conn.execute(
            """
            SELECT column_name AS column, value, COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND rule = 'allowed'
              AND severity = 'warning' AND value IS NOT NULL
            GROUP BY column_name, value
            ORDER BY count DESC, column_name, value
            LIMIT ?
            """,
            (latest["id"], limit * 2),
        ).fetchall()
    suggestions = []
    for row in rows:
        column = columns.get(row["column"])
        if column is None or engine.column_rule_severity(
            column, "allowed"
        ) != "warning":
            continue
        if row["value"] in (column.get("allowed") or []):
            continue
        suggestions.append(
            {
                "column": row["column"],
                "value": row["value"],
                "count": row["count"],
                "run_id": latest["id"],
            }
        )
        if len(suggestions) >= limit:
            break
    return suggestions


def add_allowed_value(
    db_path, dataset_id, user_id, column_name, value, run_id=None
):
    """Add one value to an allowed list whose rule is warning severity.

    Saves a new immutable contract version and an audit entry, like a
    contract edit. Returns (new_version_no, None) on success or
    (None, plain_error). Guards: owner only, the column exists, its
    severity is warning, it has an allowed list, the value is new and
    within the contract limits (validate_contract re-checks all caps).
    The audit metadata carries counts and version numbers only, never
    the value itself.
    """
    if not isinstance(value, str) or not value or len(value) > engine.MAX_ALLOWED_VALUE:
        return None, "That value cannot be added to the allowed list."
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
        target = None
        for column in contract.get("columns", []):
            if isinstance(column, dict) and column.get("name") == column_name:
                target = column
                break
        if target is None:
            return None, "That column is not in the current contract."
        if engine.column_rule_severity(target, "allowed") != "warning":
            return None, (
                "One-click add is only for warning-severity "
                "allowed-values rules. Edit the contract to change "
                "an error rule."
            )
        allowed = target.get("allowed")
        if not allowed:
            return None, "That column has no allowed-values list."
        if value in allowed:
            return None, "That value is already allowed."
        if run_id is not None:
            latest = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT 1",
                (dataset_id,),
            ).fetchone()
            if latest is None or latest["id"] != run_id:
                return None, (
                    "A newer run has arrived since this suggestion. "
                    "Review the latest run before adding values."
                )
        if not engine.value_satisfies_column(target, value):
            return None, (
                "That value breaks another rule on this column "
                "(type, range, or pattern), so it cannot be allowed "
                "without editing the contract."
            )
        target["allowed"] = [*allowed, value]
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
            " created_by_user_id, change_summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                "Allowed value added from a warning",
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (contract_json, version_id, dataset_id),
        )
        _audit(
            conn,
            "allowed_value_added",
            f"Allowed value added; contract version {new_no} created",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            allowed_count=len(target["allowed"]),
        )
        return new_no, None
