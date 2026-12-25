"""Group rename transition lifecycle (track HA).

Extracted verbatim from group_rename.py; group_rename re-exports
every name here so existing callers are unchanged. Leaf module:
imports dbconn, timeutil, and the standard library only; never
imports group_rename or store. Patch target for these functions
is group_rename_transitions.

Track SD: the completion step moved to
group_rename_transition_complete and is re-exported below. The
delivery and expiry drivers resolve the name through this
module's globals at call time, so patching it here governs them;
patching the leaf attribute does not reach the drivers.
"""

from datetime import datetime

import dbconn
import timeutil

import group_rename_transition_complete as _complete_module

_connect = dbconn.connect

_utc_now = timeutil.utc_now_iso

_complete_group_rename_transition = (
    _complete_module._complete_group_rename_transition
)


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
