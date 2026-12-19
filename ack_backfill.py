"""Legacy acknowledgement backfill (track LQ ack lifecycle split).

Extracted verbatim from ack_lifecycle.py: recording standard
guards on legacy acknowledgements from the delivery just
saved. ack_lifecycle re-exports the name so existing callers
are unchanged; patch it in this module, the canonical home.
Leaf module: imports ack_core, ack_review, audit, timeutil,
and the standard library only; never imports ack_lifecycle,
acks, or store.
"""

import json
from datetime import timedelta
from decimal import Decimal

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
ack_cadence_windows = _ack_core_module.ack_cadence_windows
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot

import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)


def backfill_legacy_acknowledgements(
    db_path, matcher, run_id, now=None
):
    """Record standard guards on legacy acknowledgements from
    the delivery just saved.

    The delivery itself was judged under the old unlimited
    terms; from the next delivery the recorded ceiling and
    deviation bound apply. Only fields still missing are
    filled, so values the owner set explicitly beforehand are
    kept. The update is conditional on the fields still being
    missing, so concurrent deliveries backfill once. Recorded
    guards stay provisional for ACK_BACKFILL_PROVISIONAL_DAYS:
    the owner can confirm, adjust, or roll back to unlimited,
    and silence auto-confirms with an alert. An
    acknowledgement the owner already rolled back is skipped:
    unlimited is then the explicit choice, not an oversight.
    Backfilling also clears any forced-review deadline.
    Returns one dict per acknowledgement backfilled, for the
    owner alert; the audit entry is written here, metadata
    only.
    """
    now_dt = now or timeutil.utc_now()
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return []
    backfilled = []
    cadence_cache = {}
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            if not info.get("legacy"):
                continue
            ack = conn.execute(
                "SELECT a.*, d.user_id, d.workspace_id,"
                " d.name AS dataset_name"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ?",
                (ack_id,),
            ).fetchone()
            if ack is None or ack["revoked_at"]:
                continue
            if ack["backfill_declined_at"]:
                continue
            if ack["scope"] == "next_delivery":
                # It ends with this delivery; recording guards
                # for a next delivery that will never use it
                # would only confuse the alert.
                continue
            numeric = ack["rule"] in NUMERIC_AGGREGATE_RULES
            needs_volume = (
                ack["ceiling"] is None
                or ack["observed_count"] is None
            )
            needs_deviation = (
                numeric and ack["deviation_bound"] is None
            )
            if not needs_volume and not needs_deviation:
                continue
            # Provisional window scales with delivery cadence
            # so a monthly file gets a second delivery before
            # silence confirms limits learned from one file.
            if ack["dataset_id"] not in cadence_cache:
                cadence_cache[ack["dataset_id"]] = (
                    ack_cadence_windows(
                        db_path, ack["dataset_id"]
                    )
                )
            windows = cadence_cache[ack["dataset_id"]]
            provisional_days = windows["provisional_days"]
            provisional_basis = json.dumps(
                cadence_basis_snapshot(
                    windows, "provisional", now=now_dt
                )
            )
            provisional_until = (
                now_dt + timedelta(days=provisional_days)
            ).isoformat()
            matched = info.get("matched", 0)
            observed_count = (
                matched
                if ack["observed_count"] is None
                else ack["observed_count"]
            )
            ceiling = (
                ack_ceiling_for(matched)
                if ack["ceiling"] is None
                else ack["ceiling"]
            )
            observed_deviation = _decimal_or_none(
                ack["observed_deviation"]
            )
            deviation_bound = _decimal_or_none(
                ack["deviation_bound"]
            )
            bounds_by_group = ack["deviation_bounds_by_group"]
            if needs_deviation:
                deviations = info.get(
                    "backfill_deviations", {}
                )
                numeric_deviations = [
                    number for number in deviations.values()
                    if number is not None
                ]
                observed_deviation = max(
                    numeric_deviations, key=abs,
                    default=Decimal(0),
                )
                deviation_bound = ack_deviation_bound_for(
                    abs(observed_deviation)
                )
                if (
                    ack["rule"] == "group_sum_equals"
                    and ack["group_value"] is None
                ):
                    per_group = {
                        name: (
                            number
                            if number is not None
                            else Decimal(0),
                            ack_deviation_bound_for(
                                abs(
                                    number
                                    if number is not None
                                    else Decimal(0)
                                )
                            ),
                        )
                        for name, number in deviations.items()
                        if name is not None
                    }
                    bounds_by_group = (
                        _deviation_bounds_by_group_text(per_group)
                        if per_group else None
                    )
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
                continue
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
            backfilled.append({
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
            })
    return backfilled
