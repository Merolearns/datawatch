"""Warning acknowledgement lifecycle (track FN acks split).

Extracted verbatim from acks.py: legacy backfill with its
provisional confirm/adjust/rollback flow. Review deadlines,
archive, and queues live in ack_review.py (track GP). acks re-exports every name here so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_core, ack_matcher, audit, timeutil, and the
standard library only.
"""

import json
from datetime import timedelta
from decimal import Decimal

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
ACK_SNAPSHOT_HISTORY_KEEP = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
)
MAX_ACK_CEILING = _ack_core_module.MAX_ACK_CEILING
MAX_ACK_DEVIATION_BOUND = (
    _ack_core_module.MAX_ACK_DEVIATION_BOUND
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)
_utc_now = _ack_core_module._utc_now
ack_cadence_windows = _ack_core_module.ack_cadence_windows
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active
_ack_status = _ack_matcher_module._ack_status





# Track GP: snapshot history, review deadlines, archive, and
# queues live in ack_review.py; re-exported here so every
# existing caller is unchanged. Patch them in ack_review.
import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)
set_ack_review_deadline = (
    _ack_review_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_review_module.mark_ack_review_alerted
)
snooze_ack_review_deadline = (
    _ack_review_module.snooze_ack_review_deadline
)
clear_ack_review_deadline = (
    _ack_review_module.clear_ack_review_deadline
)
set_dataset_archived = _ack_review_module.set_dataset_archived
ack_review_queue = _ack_review_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_review_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = _ack_review_module.upcoming_ack_expiries
latest_warning_groups = _ack_review_module.latest_warning_groups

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


def adjust_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id,
    ceiling=None, deviation_bound=None, now=None,
):
    """Owner replaces provisional recorded guards with explicit
    values (either may be set; at least one is required) and
    confirms them in the same action. Unlike the raise
    routes, adjusting may lower a limit the backfill recorded
    from an anomalous delivery. Audited with the values set.
    Returns (True, None) or (False, plain_error)."""
    if ceiling is None and deviation_bound is None:
        return False, (
            "Enter a ceiling, a deviation bound, or both to "
            "adjust the provisional limits."
        )
    if ceiling is not None and (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    parsed_bound = None
    if deviation_bound is not None:
        parsed_bound = _decimal_or_none(deviation_bound)
        if (
            parsed_bound is None
            or parsed_bound <= 0
            or parsed_bound > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The deviation bound must be a number above 0 "
                "and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
            )
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        if (
            parsed_bound is not None
            and ack["rule"] not in NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound "
                "to adjust."
            )
        new_ceiling = (
            ceiling if ceiling is not None else ack["ceiling"]
        )
        new_bound = (
            _decimal_text(parsed_bound)
            if parsed_bound is not None
            else ack["deviation_bound"]
        )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        bounds_by_group = ack["deviation_bounds_by_group"]
        if parsed_bound is not None and per_group:
            # The adjusted bound caps every group but never
            # raises one: a group recorded tighter than the
            # adjusted value keeps its tighter bound, so
            # adjusting cannot silently loosen any group.
            bounds_by_group = _deviation_bounds_by_group_text({
                name: (observed, min(bound, parsed_bound))
                for name, (observed, bound)
                in per_group.items()
            })
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " ceiling = ?, deviation_bound = ?,"
            " deviation_bounds_by_group = ?,"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (
                new_ceiling,
                new_bound,
                bounds_by_group,
                now_iso,
                ack_id,
            ),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_adjusted", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_adjusted",
            "Provisional acknowledgement limits adjusted",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            ceiling=new_ceiling,
            previous_deviation_bound=ack["deviation_bound"],
            deviation_bound=new_bound,
        )
        return True, None


def rollback_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner rolls provisional recorded guards back to
    unlimited. The acknowledgement stays active on the old
    terms and later deliveries do not re-record guards: the
    decline is explicit and audited. Returns (True, None) or
    (False, plain_error)."""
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
            " observed_count = NULL, ceiling = NULL,"
            " observed_deviation = NULL,"
            " deviation_bound = NULL,"
            " deviation_bounds_by_group = NULL,"
            " materiality_percent = NULL,"
            " backfilled_at = NULL,"
            " backfill_provisional_until = NULL,"
            " provisional_basis = NULL,"
            " backfill_declined_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_rolled_back",
            ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_rolled_back",
            "Provisional acknowledgement limits rolled back",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            previous_deviation_bound=ack["deviation_bound"],
        )
        return True, None


def provisional_backfills_expiring(db_path, now=None, days=3):
    """Provisional recorded guards whose auto-confirm date
    falls within the next days, for the reminder alert."""
    now = now or timeutil.utc_now()
    until = (now + timedelta(days=days)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until > ?"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now.isoformat(), until),
        ).fetchall()
    return [dict(row) for row in rows]


def confirm_expired_provisional_backfills(db_path, now=None):
    """Auto-confirm provisional guards whose review window has
    passed. Returns one dict per acknowledgement confirmed,
    for the owner alert; audited here, metadata only. Sample
    datasets are excluded like other acknowledgement alerts.
    """
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    confirmed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT a.*, d.user_id, d.workspace_id,"
            " d.name AS dataset_name, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now_iso,),
        ).fetchall()
        for ack in rows:
            if _is_sample_contract_json(ack["contract_json"]):
                continue
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " backfill_provisional_until = NULL,"
                " backfill_confirmed_at = ?"
                " WHERE id = ?"
                " AND backfill_provisional_until IS NOT NULL"
                " AND backfill_provisional_until <= ?",
                (now_iso, ack["id"], now_iso),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack["id"], "provisional",
                "provisional_auto_confirmed",
                ack["provisional_basis"],
                ack["backfill_provisional_until"], now_iso,
            )
            _audit(
                conn,
                "warning_acknowledgement_backfill_auto_confirmed",
                "Provisional acknowledgement limits "
                "auto-confirmed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                ceiling=ack["ceiling"],
                deviation_bounded=(
                    ack["deviation_bound"] is not None
                ),
            )
            confirmed.append({
                "id": ack["id"],
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "ceiling": ack["ceiling"],
                "deviation_bound": ack["deviation_bound"],
            })
    return confirmed
