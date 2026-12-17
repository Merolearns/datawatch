"""Acknowledgement allocation and refill (track FJ).

Extracted verbatim from acks.py: aggregate caps, the refill
queue and its persisted slot clock, orphan slot expiry, and
matched-count recording with refill credit. acks re-exports
every name here so existing callers are unchanged. Leaf
module: imports ack_core, audit, timeutil, and the standard
library only; never imports acks.
"""

from datetime import timedelta

import ack_core as _ack_core_module
import audit as _audit_module
import timeutil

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


def ack_refill_slot_times(db_path, dataset_id):
    """Persisted refill queue time per rule identity, keyed the
    way the matcher keys slots: (column or None, rule)."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT column_name, rule, queue_time"
            " FROM ack_refill_slots WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
    return {
        (row["column_name"] or None, row["rule"]): row["queue_time"]
        for row in rows
    }


def ack_refill_queue(ack_list, slot_queue_times=None):
    """Refill queue order for the dataset page, computed exactly
    as the matcher computes it: acknowledgements sharing a column
    and rule kind share one slot, a slot queues by the latest
    credit-or-creation time among its active members (never ahead
    of the current credit cycle for sleepers, never behind the
    persisted slot clock), never-credited slots go before credited
    ones at equal time, and the oldest member id breaks ties.
    Returns ordered slots with 1-based positions and member ids,
    so the page can show both the order and the grouping."""
    active = [a for a in ack_list if a.get("active")]
    credited_stamps = [
        a["last_refill_at"] for a in active
        if a.get("last_refill_at")
    ]
    sleeper_floor = min(credited_stamps) if credited_stamps else ""
    slots = {}
    for ack in active:
        slot = (ack["column_name"] or None, ack["rule"])
        stamp = ack.get("last_refill_at") or max(
            ack.get("created_at") or "", sleeper_floor)
        entry = slots.setdefault(slot, {
            "column_name": slot[0],
            "rule": slot[1],
            "queue_time": "",
            "credited": False,
            "member_ids": [],
        })
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        if ack.get("last_refill_at"):
            entry["credited"] = True
        entry["member_ids"].append(ack["id"])
    for slot, stamp in (slot_queue_times or {}).items():
        entry = slots.get(slot)
        if entry is None:
            continue
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        entry["credited"] = True
    ordered = sorted(
        slots.values(),
        key=lambda e: (
            e["queue_time"],
            1 if e["credited"] else 0,
            min(e["member_ids"]),
        ),
    )
    for position, entry in enumerate(ordered, start=1):
        entry["position"] = position
        entry["member_ids"].sort()
    return ordered


def expire_orphan_refill_slots(db_path, now=None):
    """Delete persisted refill slots whose rule identity has no
    acknowledgement rows left and that have not updated in
    REFILL_SLOT_ORPHAN_DAYS days. A slot with any member rows,
    even revoked ones, is kept: reactivation rejoins at the slot
    stamp. Each expiry is audited to the dataset owner. Returns
    the expired slots."""
    now_dt = now or timeutil.utc_now()
    cutoff = (
        now_dt - timedelta(days=REFILL_SLOT_ORPHAN_DAYS)
    ).isoformat()
    expired = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT s.dataset_id, s.column_name, s.rule,"
            " s.queue_time, s.updated_at, d.user_id,"
            " d.workspace_id"
            " FROM ack_refill_slots s"
            " JOIN datasets d ON d.id = s.dataset_id"
            " WHERE s.updated_at < ?"
            " AND NOT EXISTS ("
            "  SELECT 1 FROM warning_acknowledgements a"
            "  WHERE a.dataset_id = s.dataset_id"
            "  AND a.column_name = s.column_name"
            "  AND a.rule = s.rule)"
            " ORDER BY s.dataset_id, s.column_name, s.rule",
            (cutoff,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "DELETE FROM ack_refill_slots"
                " WHERE dataset_id = ? AND column_name = ?"
                " AND rule = ?",
                (row["dataset_id"], row["column_name"],
                 row["rule"]),
            )
            _audit(
                conn,
                "acknowledgement_refill_slot_expired",
                "Unused refill queue place expired; "
                "no records were deleted",
                row["user_id"],
                row["workspace_id"],
                row["dataset_id"],
            )
            expired.append({
                "dataset_id": row["dataset_id"],
                "column_name": row["column_name"] or None,
                "rule": row["rule"],
                "queue_time": row["queue_time"],
                "updated_at": row["updated_at"],
            })
    return expired


def record_ack_matched_counts(
    db_path, matcher, run_id, delivery=True
):
    """Persist each acknowledgement's matched volume on the run
    just saved, for the near-ceiling indicator. Matched includes
    warnings past the ceiling: that volume is exactly what the
    indicator must not hide. On a real delivery, acknowledgements
    that received refill credit are stamped with this run, so
    refill priority rotates to the least recently credited on
    the next delivery; scheduled re-checks never move the
    rotation."""
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET last_matched_count = ?,"
                "     last_matched_run_id = ?"
                " WHERE id = ?",
                (info.get("matched", 0), run_id, ack_id),
            )
            # Trend history: one row per delivery the
            # acknowledgement was in force for, pruned to the
            # newest rows so the table stays bounded.
            conn.execute(
                "INSERT INTO ack_matched_history"
                " (acknowledgement_id, run_id, matched_count,"
                "  created_at) VALUES (?, ?, ?, ?)",
                (ack_id, run_id, info.get("matched", 0), _utc_now()),
            )
            conn.execute(
                "DELETE FROM ack_matched_history"
                " WHERE acknowledgement_id = ? AND id NOT IN"
                " (SELECT id FROM ack_matched_history"
                "  WHERE acknowledgement_id = ?"
                "  ORDER BY id DESC LIMIT ?)",
                (ack_id, ack_id, ACK_MATCHED_HISTORY_KEEP),
            )
        if delivery:
            credited_ids = [
                ack_id
                for ack_id in getattr(
                    matcher, "refill_credited", []
                )
                if ack_id in ack_info
            ]
            credited_slots = set()
            for ack_id in credited_ids:
                row = conn.execute(
                    "SELECT dataset_id, column_name, rule"
                    " FROM warning_acknowledgements"
                    " WHERE id = ?",
                    (ack_id,),
                ).fetchone()
                if row is not None:
                    credited_slots.add((
                        row["dataset_id"],
                        row["column_name"],
                        row["rule"],
                    ))
            # Credit lands on the whole rule-identity slot,
            # not only the member that took the refill, so
            # the slot rotates as one queue position. Every
            # member in the dataset is stamped, active or
            # not, so a reactivated member rejoins at the
            # slot stamp instead of its old one, and the
            # persisted slot clock only moves forward.
            now_iso = _utc_now()
            for dataset_id, stored_column, rule in credited_slots:
                conn.execute(
                    "UPDATE warning_acknowledgements"
                    " SET last_refill_at = ?"
                    " WHERE dataset_id = ?"
                    " AND column_name = ? AND rule = ?"
                    " AND (last_refill_at IS NULL"
                    "      OR last_refill_at < ?)",
                    (
                        now_iso, dataset_id, stored_column,
                        rule, now_iso,
                    ),
                )
                conn.execute(
                    "INSERT INTO ack_refill_slots"
                    " (dataset_id, column_name, rule,"
                    "  queue_time, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (dataset_id, column_name, rule)"
                    " DO UPDATE SET"
                    " queue_time = max(queue_time,"
                    "                  excluded.queue_time),"
                    " updated_at = max(updated_at,"
                    "                  excluded.updated_at)",
                    (
                        dataset_id, stored_column, rule,
                        now_iso, now_iso,
                    ),
                )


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
