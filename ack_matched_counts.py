"""Acknowledgement matched-count recording (track QT).

Extracted verbatim from ack_refill.py: persisting each
acknowledgement's matched volume on the run just saved, the
bounded trend history, and the refill credit stamping that
rotates refill priority on real deliveries. ack_refill
re-exports the name here so existing callers are unchanged.
Leaf module: imports ack_core and the standard library only;
never imports ack_refill, ack_allocation, acks, or store.
Patch helpers here, not on ack_refill, when a test needs to
change behavior.
"""

import ack_core as _ack_core_module

_connect = _ack_core_module._connect
_utc_now = _ack_core_module._utc_now
ACK_MATCHED_HISTORY_KEEP = _ack_core_module.ACK_MATCHED_HISTORY_KEEP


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
