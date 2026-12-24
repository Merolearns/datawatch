"""Account export per-dataset acknowledgement lists (track PC).

Leaf module: imports export_caps only and never imports
account_export_dataset, account_export_sections, account_export,
or store. account_export_dataset re-exports the three helpers so
existing callers are unchanged; patch the helpers here, not
through account_export_dataset. Caps are read through
export_caps, which stays canonical for patching.
"""

import export_caps


def _export_acknowledgements(conn, dataset_id, ranged, offset_of):
    """Warning acknowledgements for one dataset; returns the rows
    and the ranged total."""
    a_clause, a_params = ranged("created_at")
    acks_total = conn.execute(
        "SELECT COUNT(*) FROM warning_acknowledgements"
        " WHERE dataset_id = ?" + a_clause,
        (dataset_id, *a_params),
    ).fetchone()[0]
    acknowledgements = [
        dict(row)
        for row in conn.execute(
            "SELECT id, column_name, rule, value, note,"
            " scope, expires_at, consumed_at,"
            " consumed_run_id, revoked_at, created_at,"
            " observed_count, ceiling, group_value,"
            " observed_deviation, deviation_bound,"
            " deviation_bounds_by_group,"
            " materiality_percent, backfilled_at,"
            " backfill_provisional_until,"
            " backfill_confirmed_at,"
            " backfill_declined_at,"
            " review_deadline_at, review_snoozed_at,"
            " review_snooze_reason,"
            " provisional_basis, review_basis,"
            " last_refill_at"
            " FROM warning_acknowledgements"
            " WHERE dataset_id = ?" + a_clause
            + " ORDER BY id DESC LIMIT ? OFFSET ?",
            (dataset_id, *a_params,
             export_caps.EXPORT_MAX_ACKS_PER_DATASET,
             offset_of("warning_acknowledgements")),
        )
    ]
    return acknowledgements, acks_total


def _export_acknowledgement_history(conn, dataset_id, ranged,
                                    offset_of):
    """Acknowledgement snapshot history for one dataset; returns
    the rows and the ranged total."""
    h_clause, h_params = ranged("h.created_at")
    history_total = conn.execute(
        "SELECT COUNT(*) FROM ack_snapshot_history h"
        " JOIN warning_acknowledgements a"
        "  ON a.id = h.acknowledgement_id"
        " WHERE a.dataset_id = ?" + h_clause,
        (dataset_id, *h_params),
    ).fetchone()[0]
    snapshot_history = [
        dict(row)
        for row in conn.execute(
            "SELECT h.acknowledgement_id,"
            " h.kind, h.event, h.basis_json,"
            " h.window_days, h.operative_date,"
            " h.created_at"
            " FROM ack_snapshot_history h"
            " JOIN warning_acknowledgements a"
            "  ON a.id = h.acknowledgement_id"
            " WHERE a.dataset_id = ?" + h_clause
            + " ORDER BY h.id DESC LIMIT ? OFFSET ?",
            (dataset_id, *h_params,
             export_caps.EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET,
             offset_of(
                 "acknowledgement_snapshot_history")),
        )
    ]
    return snapshot_history, history_total


def _export_acknowledgement_refill_slots(conn, dataset_id, ranged,
                                         offset_of):
    """Acknowledgement refill slots for one dataset; returns the
    rows and the ranged total."""
    s_clause, s_params = ranged("updated_at")
    slots_total = conn.execute(
        "SELECT COUNT(*) FROM ack_refill_slots"
        " WHERE dataset_id = ?" + s_clause,
        (dataset_id, *s_params),
    ).fetchone()[0]
    refill_slots = [
        dict(row)
        for row in conn.execute(
            "SELECT column_name, rule,"
            " queue_time, updated_at"
            " FROM ack_refill_slots"
            " WHERE dataset_id = ?" + s_clause
            + " ORDER BY column_name, rule"
            " LIMIT ? OFFSET ?",
            (dataset_id, *s_params,
             export_caps.EXPORT_MAX_REFILL_SLOTS_PER_DATASET,
             offset_of("acknowledgement_refill_slots")),
        )
    ]
    return refill_slots, slots_total
