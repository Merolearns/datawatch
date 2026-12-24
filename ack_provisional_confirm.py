"""Provisional acknowledgement lookup and confirm (track QB).

Extracted verbatim from ack_provisional.py: the shared
provisional lookup and the owner action that confirms
provisional recorded guards as final. ack_provisional
re-exports both names so existing callers are unchanged;
patch them in this module, the canonical home. Leaf module:
imports ack_core, ack_matcher, ack_review, audit, timeutil,
and the standard library only; it never imports
ack_provisional.
"""

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
_owned_dataset = _ack_core_module._owned_dataset

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active

import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)


def _provisional_ack(conn, ack_id, dataset_id, user_id, now_iso):
    """(dataset row, ack row, error) for provisional actions."""
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None, None, "Dataset not found."
    ack = conn.execute(
        "SELECT * FROM warning_acknowledgements"
        " WHERE id = ? AND dataset_id = ?",
        (ack_id, dataset_id),
    ).fetchone()
    if ack is None or not _ack_is_active(
        ack, row["current_contract_version_id"], now_iso
    ):
        return row, None, "That acknowledgement is no longer active."
    if not ack["backfill_provisional_until"]:
        return row, None, (
            "That acknowledgement has no provisional recorded "
            "limits to review."
        )
    return row, ack, None


def confirm_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner confirms provisional recorded guards as final.
    Returns (True, None) or (False, plain_error). Audited."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_confirmed", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_confirmed",
            "Provisional acknowledgement limits confirmed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            ceiling=ack["ceiling"],
            deviation_bounded=ack["deviation_bound"] is not None,
        )
        return True, None
