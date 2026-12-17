"""Group rename transition lifecycle (track HA).

Extracted verbatim from group_rename.py; group_rename re-exports
every name here so existing callers are unchanged. Leaf module:
imports audit, dbconn, engine, timeutil, and the standard library
only; never imports group_rename or store. Patch target for these
functions is group_rename_transitions.
"""

import json
from datetime import datetime

import audit as _audit_module
import dbconn
import engine
import timeutil

_audit = _audit_module._audit

_connect = dbconn.connect

_utc_now = timeutil.utc_now_iso


def list_group_rename_transitions(db_path, dataset_id):
    """Active accept-both transitions for the dataset page."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, list_name, rule_index, group_by, old_value,"
            " new_value, remaining_deliveries, expires_at, created_at"
            " FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " ORDER BY id",
            (dataset_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def active_group_aliases(db_path, dataset_id):
    """Presence aliases from active rename transitions.

    Each alias lets either the old or the new name satisfy the
    expected-group presence check for the rules reading that
    list, while both names stay listed (so strict mode flags
    neither). Engine.validate applies an alias only when both
    names are in the rule's expected list.
    """
    return [
        {
            "list_name": row["list_name"] or None,
            "rule_index": row["rule_index"],
            "group_by": row["group_by"],
            "old": row["old_value"],
            "new": row["new_value"],
        }
        for row in list_group_rename_transitions(db_path, dataset_id)
    ]


def _complete_group_rename_transition(conn, transition, reason):
    """Drop the old name at the end of a transition.

    Runs inside the caller's transaction. Returns a completion
    dict for alert dispatch, or None when the transition was
    already completed. When the list no longer holds both names
    the transition is superseded and nothing changes; when the
    drop would break the contract the transition ends blocked
    and the owner is alerted to edit the list by hand. Audit
    metadata carries counts and version numbers only.
    """
    row = conn.execute(
        "SELECT d.*, u.id AS owner_id FROM datasets d"
        " JOIN users u ON u.id = d.user_id WHERE d.id = ?",
        (transition["dataset_id"],),
    ).fetchone()
    if row is None:
        return None
    contract = json.loads(row["contract_json"])
    list_name = transition["list_name"] or None
    if list_name:
        values = (contract.get("expected_lists") or {}).get(list_name)
    else:
        rules = contract.get("cross_rules") or []
        index = transition["rule_index"]
        values = (
            rules[index].get("expected_groups")
            if 0 <= index < len(rules)
            and isinstance(rules[index], dict)
            else None
        )
    old = transition["old_value"]
    new = transition["new_value"]
    dropped = False
    blocked = False
    new_no = None
    if (
        isinstance(values, list)
        and old in values
        and new in values
    ):
        kept = [value for value in values if value != old]
        if list_name:
            contract["expected_lists"][list_name] = kept
        else:
            contract["cross_rules"][transition["rule_index"]][
                "expected_groups"
            ] = kept
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError:
            blocked = True
        else:
            prev_no = conn.execute(
                "SELECT MAX(version_no) FROM contract_versions"
                " WHERE dataset_id = ?",
                (transition["dataset_id"],),
            ).fetchone()[0] or 0
            new_no = prev_no + 1
            contract_json = json.dumps(contract)
            version_id = conn.execute(
                "INSERT INTO contract_versions (dataset_id,"
                " version_no, contract_json, created_by_user_id,"
                " change_summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    transition["dataset_id"],
                    new_no,
                    contract_json,
                    transition["created_by_user_id"],
                    "Expected group rename transition finished",
                    _utc_now(),
                ),
            ).lastrowid
            conn.execute(
                "UPDATE datasets SET contract_json = ?,"
                " current_contract_version_id = ? WHERE id = ?",
                (contract_json, version_id, transition["dataset_id"]),
            )
            dropped = True
    cur = conn.execute(
        "UPDATE group_rename_transitions SET completed_at = ?,"
        " completion_reason = ? WHERE id = ?"
        " AND completed_at IS NULL",
        (
            _utc_now(),
            "blocked" if blocked else reason,
            transition["id"],
        ),
    )
    if not cur.rowcount:
        return None
    _audit(
        conn,
        "expected_group_rename_transition_completed",
        "Expected group rename transition finished",
        transition["created_by_user_id"],
        row["workspace_id"],
        transition["dataset_id"],
        dropped=dropped,
        blocked=blocked,
        reason=reason,
        new_version_no=new_no,
        named_list=bool(list_name),
    )
    return {
        "id": transition["id"],
        "dataset_id": transition["dataset_id"],
        "dataset_name": row["name"],
        "dropped": dropped,
        "blocked": blocked,
        "reason": reason,
    }


def record_group_rename_delivery(db_path, dataset_id):
    """Count one delivery against delivery-based transitions.

    Called after a manual, API, or URL delivery is saved; the
    delivery that spends the last count still judged with both
    names, and the old name drops for the next one. Returns
    completion dicts for alert dispatch.
    """
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " AND remaining_deliveries IS NOT NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
        for transition in rows:
            remaining = transition["remaining_deliveries"] - 1
            conn.execute(
                "UPDATE group_rename_transitions"
                " SET remaining_deliveries = ? WHERE id = ?",
                (max(remaining, 0), transition["id"]),
            )
            if remaining <= 0:
                done = _complete_group_rename_transition(
                    conn, dict(transition), "deliveries"
                )
                if done:
                    completed.append(done)
    return completed


def expire_group_rename_transitions(db_path, now=None):
    """Finish day-based transitions whose span has ended.

    Scheduler tick entry point. Returns completion dicts for
    alert dispatch.
    """
    now_iso = (
        now.isoformat()
        if isinstance(now, datetime)
        else now or _utc_now()
    )
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE completed_at IS NULL AND expires_at IS NOT NULL"
            " AND expires_at <= ? ORDER BY id",
            (now_iso,),
        ).fetchall()
        for transition in rows:
            done = _complete_group_rename_transition(
                conn, dict(transition), "days"
            )
            if done:
                completed.append(done)
    return completed
