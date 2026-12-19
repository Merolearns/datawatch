"""Acknowledgement allocation caps (track FJ).

Extracted verbatim from acks.py: the aggregate caps. acks
re-exports every name here so existing callers are unchanged.
Leaf module: imports ack_core and audit only; never imports
acks. The refill queue, orphan slot expiry, and matched-count
recording moved to ack_refill.py (track LJ) and are
re-exported below.
"""

import ack_core as _ack_core_module
import audit as _audit_module

_audit = _audit_module._audit
_connect = _ack_core_module._connect
_utc_now = _ack_core_module._utc_now
_owned_dataset = _ack_core_module._owned_dataset
_decimal_text = _ack_core_module._decimal_text
_decimal_or_none = _ack_core_module._decimal_or_none
MAX_ACK_AGGREGATE_CAP = _ack_core_module.MAX_ACK_AGGREGATE_CAP
MAX_ACK_DEVIATION_BOUND = _ack_core_module.MAX_ACK_DEVIATION_BOUND
REFILL_SLOT_ORPHAN_DAYS = _ack_core_module.REFILL_SLOT_ORPHAN_DAYS
ACK_MATCHED_HISTORY_KEEP = _ack_core_module.ACK_MATCHED_HISTORY_KEEP

# Track LJ: the refill queue and matched counts live in
# ack_refill.py; re-exported here so every existing caller
# is unchanged. Patch them in ack_refill, the canonical module.
import ack_refill as _ack_refill_module
ack_refill_slot_times = _ack_refill_module.ack_refill_slot_times
ack_refill_queue = _ack_refill_module.ack_refill_queue
expire_orphan_refill_slots = (
    _ack_refill_module.expire_orphan_refill_slots
)
record_ack_matched_counts = (
    _ack_refill_module.record_ack_matched_counts
)


def set_ack_aggregate_cap(db_path, dataset_id, user_id, cap):
    """Set or clear (cap None) the dataset cap on total
    acknowledged warnings per delivery. Owner only, audit-logged
    with counts. Clearing returns to the derived default.
    Returns (True, None) or (False, plain_error)."""
    if cap is not None and (
        not isinstance(cap, int)
        or isinstance(cap, bool)
        or cap < 1
        or cap > MAX_ACK_AGGREGATE_CAP
    ):
        return False, (
            "The dataset acknowledgement cap must be a whole "
            f"number between 1 and {MAX_ACK_AGGREGATE_CAP:,}, or "
            "blank for the derived default."
        )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_cap"]
        conn.execute(
            "UPDATE datasets SET ack_aggregate_cap = ? WHERE id = ?",
            (cap, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_cap_set",
            "Dataset acknowledgement aggregate cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_cap=previous,
            aggregate_cap=cap,
        )
        return True, None


def set_ack_aggregate_deviation_cap(
    db_path, dataset_id, user_id, cap
):
    """Set or clear (cap None) the dataset cap on total
    acknowledged absolute deviation per delivery. Owner only,
    audit-logged with the values set. Clearing returns to the
    derived default. Returns (True, None) or
    (False, plain_error)."""
    parsed = None
    if cap is not None:
        parsed = _decimal_or_none(cap)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The dataset aggregate deviation cap must be "
                "a number above 0 and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}, "
                "or blank for the derived default."
            )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_deviation_cap"]
        value = (
            _decimal_text(parsed) if parsed is not None else None
        )
        conn.execute(
            "UPDATE datasets"
            " SET ack_aggregate_deviation_cap = ?"
            " WHERE id = ?",
            (value, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_deviation_cap_set",
            "Dataset acknowledgement aggregate deviation "
            "cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_deviation_cap=previous,
            aggregate_deviation_cap=value,
        )
        return True, None
