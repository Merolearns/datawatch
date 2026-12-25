"""Group rename transition completion (track SD).

Extracted verbatim from group_rename_transitions; that module
re-exports the name here so existing callers are unchanged. Leaf
module: imports audit, engine, timeutil, and the standard library
only; never imports group_rename_transitions, group_rename, or
store. Patch target for this function is
group_rename_transition_complete.
"""

import json

import audit as _audit_module
import engine
import timeutil

_audit = _audit_module._audit

_utc_now = timeutil.utc_now_iso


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
