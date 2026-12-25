"""Acknowledgement backfill recording (track SE split).

Extracted from ack_backfill.py: the write phase of the legacy
backfill, meaning the conditional guard update, the snapshot
history entries, the audit entry, and the result dict for
the owner alert. ack_backfill re-exports the name so
existing callers are unchanged; patch it in this module,
the canonical home. Leaf module: imports ack_core,
ack_review, and audit only; never imports ack_backfill,
ack_lifecycle, acks, or store.
"""

import audit as _audit_module

_audit = _audit_module._audit

import ack_core as _ack_core_module

_decimal_text = _ack_core_module._decimal_text

import ack_review as _ack_review_module

_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)


def record_backfill(
    conn, ack, ack_id, run_id, now_dt,
    observed_count, ceiling,
    observed_deviation, deviation_bound, bounds_by_group,
    provisional_basis, provisional_until, numeric,
):
    """Write one backfilled acknowledgement's guards.

    Runs the conditional update, which writes the guards
    only while the fields are still missing, so a concurrent
    delivery that already backfilled wins. Records the
    provisional snapshot history entry, plus the review
    deadline clearing entry when a deadline was set, writes
    the audit entry, and returns the result dict for the
    owner alert. Returns None when the update matched no
    row, meaning another delivery backfilled first.
    """
    cur = conn.execute(
        "UPDATE warning_acknowledgements SET"
        " observed_count = ?, ceiling = ?,"
        " observed_deviation = ?, deviation_bound = ?,"
        " deviation_bounds_by_group = ?,"
        " backfilled_at = ?,"
        " backfill_provisional_until = ?,"
        " provisional_basis = ?,"
        " backfill_confirmed_at = NULL,"
        " review_deadline_at = NULL,"
        " review_basis = NULL,"
        " review_warned_at = NULL,"
        " review_paused_alerted_at = NULL,"
        " review_snoozed_at = NULL,"
        " review_snooze_reason = NULL"
        " WHERE id = ? AND revoked_at IS NULL"
        " AND backfill_declined_at IS NULL"
        " AND (ceiling IS NULL"
        "      OR observed_count IS NULL"
        "      OR (? AND deviation_bound IS NULL))",
        (
            observed_count,
            ceiling,
            (
                _decimal_text(observed_deviation)
                if observed_deviation is not None
                else None
            ),
            (
                _decimal_text(deviation_bound)
                if deviation_bound is not None
                else None
            ),
            bounds_by_group,
            now_dt.isoformat(),
            provisional_until,
            provisional_basis,
            ack_id,
            1 if numeric else 0,
        ),
    )
    if cur.rowcount == 0:
        return None
    _record_snapshot_history(
        conn, ack_id, "provisional",
        "provisional_recorded", provisional_basis,
        provisional_until, now_dt.isoformat(),
    )
    if ack["review_deadline_at"]:
        _record_snapshot_history(
            conn, ack_id, "review",
            "review_deadline_cleared",
            ack["review_basis"],
            ack["review_deadline_at"],
            now_dt.isoformat(),
        )
    _audit(
        conn,
        "warning_acknowledgement_backfilled",
        "Legacy warning acknowledgement guards recorded",
        ack["user_id"],
        ack["workspace_id"],
        ack["dataset_id"],
        acknowledgement_id=ack_id,
        run_id=run_id,
        observed_count=observed_count,
        ceiling=ceiling,
        deviation_bounded=deviation_bound is not None,
    )
    return {
        "id": ack_id,
        "dataset_id": ack["dataset_id"],
        "dataset_name": ack["dataset_name"],
        "column_name": ack["column_name"],
        "rule": ack["rule"],
        "observed_count": observed_count,
        "ceiling": ceiling,
        "deviation_bound": (
            _decimal_text(deviation_bound)
            if deviation_bound is not None else None
        ),
        "provisional_until": provisional_until,
    }
