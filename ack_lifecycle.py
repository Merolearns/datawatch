"""Warning acknowledgement lifecycle (track FN acks split).

Extracted verbatim from acks.py: legacy backfill with its
provisional confirm/adjust/rollback flow, review deadlines and
snoozes, dataset archive, and the review/near-ceiling/expiry
queues. acks re-exports every name here so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_core, ack_matcher, audit, timeutil, and the
standard library only.
"""

import json
from datetime import datetime, timedelta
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


def _record_snapshot_history(
    conn, ack_id, kind, event, basis, operative_date, now_iso
):
    """Append one cadence snapshot history row. Basis may be a
    dict, JSON text, or None (a clear with no snapshot left).
    Counts and dates only: the basis snapshot itself carries
    no acknowledged values or group names, and nothing else
    is stored here."""
    parsed = _parse_cadence_basis(basis)
    # Strict allowlist: future basis fields must not leak
    # into retained history or exports without review.
    basis_dict = (
        {
            key: parsed[key]
            for key in (
                "basis", "interval_days", "window_days",
                "capped", "floored", "set_at",
            )
            if key in parsed
        }
        if parsed else None
    )
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        "  window_days, operative_date, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ack_id,
            kind,
            event,
            json.dumps(basis_dict) if basis_dict else None,
            basis_dict.get("window_days") if basis_dict else None,
            operative_date,
            now_iso,
        ),
    )
    # Bounded retention: newest rows per acknowledgement, so
    # acknowledgement churn cannot grow history without
    # limit. The dataset page states when older rows were
    # pruned via the total it cannot show.
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id = ? AND id NOT IN"
        " (SELECT id FROM ack_snapshot_history"
        "  WHERE acknowledgement_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (ack_id, ack_id, ACK_SNAPSHOT_HISTORY_KEEP),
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


def set_ack_review_deadline(
    db_path, ack_id, deadline_iso, basis=None
):
    """Stamp a forced-review deadline once, with the cadence
    basis snapshot behind it. Returns True when this call
    set it."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ?, review_basis = ?"
            " WHERE id = ? AND review_deadline_at IS NULL"
            " AND revoked_at IS NULL AND consumed_at IS NULL",
            (
                deadline_iso,
                json.dumps(basis) if basis else None,
                ack_id,
            ),
        )
        if cur.rowcount > 0:
            _record_snapshot_history(
                conn, ack_id, "review",
                "review_deadline_set", basis, deadline_iso,
                _utc_now(),
            )
        return cur.rowcount > 0


def mark_ack_review_alerted(db_path, ack, kind, now=None):
    """Record one forced-review alert (warned or paused)
    exactly once. Returns True when this call marked it.
    The pause is audited; the warning is an alert only."""
    column = {
        "review_warned": "review_warned_at",
        "review_paused": "review_paused_alerted_at",
    }[kind]
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind == "review_paused":
            _audit(
                conn,
                "warning_acknowledgement_review_paused",
                "Legacy warning acknowledgement paused at "
                "its review deadline",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def snooze_ack_review_deadline(
    db_path, ack_id, dataset_id, user_id, reason, now=None
):
    """Snooze one forced-review deadline once, for one cadence
    window, with the owner's reason recorded on the
    acknowledgement (never in alerts or audit metadata).
    Extends from the later of now and the current deadline, so
    snoozing a paused acknowledgement resumes it. Returns
    (True, new_deadline_iso) or (False, plain_error)."""
    reason = (reason or "").strip()
    if not reason:
        return False, (
            "Enter a short reason for snoozing this review "
            "deadline."
        )
    if len(reason) > 200:
        return False, (
            "Keep the snooze reason to 200 characters or fewer."
        )
    now_dt = now or timeutil.utc_now()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, (
                "That acknowledgement is no longer active."
            )
        if not ack["review_deadline_at"] or not ack_is_legacy(
            dict(ack)
        ):
            return False, (
                "That acknowledgement has no review deadline "
                "to snooze."
            )
        if ack["review_snoozed_at"]:
            return False, (
                "This review deadline was already snoozed "
                "once. Set explicit limits, deliver a real "
                "file, or archive the dataset instead."
            )
        windows = ack_cadence_windows(db_path, dataset_id)
        window_days = windows["review_days"]
        review_basis = json.dumps(
            cadence_basis_snapshot(
                windows, "review", now=now_dt
            )
        )
        base = max(now_iso, ack["review_deadline_at"])
        new_deadline = (
            datetime.fromisoformat(base)
            + timedelta(days=window_days)
        ).isoformat()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = ?,"
            " review_basis = ?,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL,"
            " review_snoozed_at = ?,"
            " review_snooze_reason = ?"
            " WHERE id = ? AND review_snoozed_at IS NULL"
            " AND review_deadline_at IS NOT NULL",
            (
                new_deadline, review_basis, now_iso, reason,
                ack_id,
            ),
        )
        if cur.rowcount == 0:
            return False, (
                "This review deadline was already snoozed "
                "once."
            )
        _record_snapshot_history(
            conn, ack_id, "review", "review_snoozed",
            review_basis, new_deadline, now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_review_snoozed",
            "Legacy warning acknowledgement review deadline "
            "snoozed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            snooze_window_days=window_days,
        )
        return True, new_deadline


def clear_ack_review_deadline(db_path, ack, now=None):
    """Clear a forced-review deadline because the dataset
    stopped being scheduled-only (schedule disabled or a
    source URL set), so a real delivery can record limits
    again. Audited; returns True when this call cleared it.
    The snooze marker is kept, so toggling configuration
    cannot mint a fresh snooze. A paused acknowledgement is
    never cleared this way: the pause persists until
    explicit limits, a real delivery, or a snooze."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(
            "SELECT review_deadline_at, review_basis"
            " FROM warning_acknowledgements WHERE id = ?",
            (ack["id"],),
        ).fetchone()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = NULL,"
            " review_basis = NULL,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL"
            " WHERE id = ? AND review_deadline_at IS NOT NULL"
            " AND review_deadline_at > ?",
            (ack["id"], _utc_now()),
        )
        if cur.rowcount == 0:
            return False
        _record_snapshot_history(
            conn, ack["id"], "review",
            "review_deadline_cleared",
            before["review_basis"] if before else None,
            before["review_deadline_at"] if before else None,
            _utc_now(),
        )
        _audit(
            conn,
            "warning_acknowledgement_review_deadline_cleared",
            "Legacy warning acknowledgement review deadline "
            "cleared",
            ack["user_id"],
            ack["workspace_id"],
            ack["dataset_id"],
            acknowledgement_id=ack["id"],
        )
        return True


def set_dataset_archived(
    db_path, dataset_id, user_id, archived, now=None
):
    """Archive or unarchive a dataset. Archiving keeps all
    data and stops scheduling, freshness and acknowledgement
    lifecycle alerts. Review deadlines and provisional
    windows freeze: unarchiving shifts them by the archived
    duration, so remaining time is preserved and archive
    cycles cannot mint fresh windows or snoozes. Owner only,
    audited. Returns (True, None) or (False, plain_error)."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        if archived and row["archived_at"]:
            return False, "That dataset is already archived."
        if not archived and not row["archived_at"]:
            return False, "That dataset is not archived."
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (now_iso if archived else None, dataset_id),
        )
        if not archived and row["archived_at"]:
            frozen = (
                datetime.fromisoformat(now_iso)
                - datetime.fromisoformat(row["archived_at"])
            )
            if frozen.total_seconds() > 0:
                for column in (
                    "review_deadline_at",
                    "backfill_provisional_until",
                ):
                    rows = conn.execute(
                        f"SELECT id, {column} AS stamp"
                        " FROM warning_acknowledgements"
                        f" WHERE dataset_id = ?"
                        f" AND {column} IS NOT NULL",
                        (dataset_id,),
                    ).fetchall()
                    for ack_row in rows:
                        shifted = (
                            datetime.fromisoformat(
                                ack_row["stamp"]
                            )
                            + frozen
                        ).isoformat()
                        conn.execute(
                            "UPDATE warning_acknowledgements"
                            f" SET {column} = ? WHERE id = ?",
                            (shifted, ack_row["id"]),
                        )
        _audit(
            conn,
            "dataset_archived" if archived
            else "dataset_unarchived",
            "Dataset archived" if archived
            else "Dataset unarchived",
            user_id,
            row["workspace_id"],
            dataset_id,
        )
        return True, None


def ack_review_queue(db_path, user_id, now=None):
    """Acknowledgements awaiting an owner decision, per
    dataset, for the digest review queue: provisional
    recorded limits awaiting confirm, adjust, or rollback,
    and legacy acknowledgements with a forced-review
    deadline (paused ones counted apart). Returns
    {dataset_id: {provisional, review_deadline,
    review_paused, earliest_deadline}}."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " AND (a.backfill_provisional_until IS NOT NULL"
            "      OR a.review_deadline_at IS NOT NULL)"
            " AND d.archived_at IS NULL"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        if _is_sample_contract_json(row["contract_json"]):
            continue
        entry = result.setdefault(row["dataset_id"], {
            "provisional": 0,
            "review_deadline": 0,
            "review_paused": 0,
            "earliest_deadline": None,
        })
        deadlines = []
        if row["backfill_provisional_until"]:
            entry["provisional"] += 1
            deadlines.append(row["backfill_provisional_until"])
        if row["review_deadline_at"] and ack_is_legacy(row):
            if ack_review_paused(row, now_iso):
                entry["review_paused"] += 1
            else:
                entry["review_deadline"] += 1
            deadlines.append(row["review_deadline_at"])
        for deadline in deadlines:
            if (
                entry["earliest_deadline"] is None
                or deadline < entry["earliest_deadline"]
            ):
                entry["earliest_deadline"] = deadline
    return {
        dataset_id: entry
        for dataset_id, entry in result.items()
        if entry["provisional"]
        or entry["review_deadline"]
        or entry["review_paused"]
    }


def near_ceiling_acknowledgements(db_path, user_id, now=None):
    """Active acknowledgements whose latest matched volume is
    within the near-ceiling share of their ceiling, per dataset,
    for the digest. Returns {dataset_id: [entry, ...]} with the
    numbers shown; sample datasets are excluded by the caller."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.* FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.ceiling IS NOT NULL"
            " AND a.last_matched_count IS NOT NULL"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        entry = dict(row)
        if ack_near_ceiling(entry):
            result.setdefault(entry["dataset_id"], []).append(entry)
    return result


def upcoming_ack_expiries(db_path, user_id, now=None, days=7):
    """Active acknowledgements expiring within the next days,
    per dataset, for the digest. Returns {dataset_id: count}."""
    now_dt = now or timeutil.utc_now()
    horizon = (now_dt + timedelta(days=days)).isoformat()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.dataset_id, COUNT(*) AS n"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.expires_at IS NOT NULL"
            " AND a.expires_at > ? AND a.expires_at <= ?"
            " GROUP BY a.dataset_id",
            (user_id, now_iso, horizon),
        ).fetchall()
    return {row["dataset_id"]: row["n"] for row in rows}


def latest_warning_groups(db_path, dataset_id, limit=50):
    """Warning groups on the latest run, for acknowledge forms.

    Grouped by column, rule, exact value, group identity, and
    acknowledged mark from the retained violation list. When the
    run's list was truncated
    the groups may be partial; the run row says so and the page
    discloses it. Returns (run_id, groups, truncated)."""
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id, violation_metadata_json FROM runs"
            " WHERE dataset_id = ? ORDER BY created_at DESC, id DESC"
            " LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return None, [], False
        rows = conn.execute(
            """
            SELECT column_name AS column, rule, value, acknowledged,
                   group_value, group_by, rule_fingerprint,
                   COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND severity = 'warning'
            GROUP BY column_name, rule, value, acknowledged,
                     group_value, group_by, rule_fingerprint
            ORDER BY acknowledged, count DESC, column_name, rule, value
            LIMIT ?
            """,
            (latest["id"], limit),
        ).fetchall()
    truncated = False
    if latest["violation_metadata_json"]:
        truncated = bool(
            json.loads(latest["violation_metadata_json"]).get(
                "violations_truncated"
            )
        )
    groups = []
    for row in rows:
        group = dict(row)
        group["acknowledged"] = bool(group["acknowledged"])
        group["run_id"] = latest["id"]
        groups.append(group)
    # The violation flag is a run-time snapshot: a warning
    # acknowledged after that run still offered an Acknowledge
    # button, and resubmitting only earned an overlap error.
    # Mark groups an active acknowledgement already covers.
    now_iso = timeutil.utc_now().isoformat()
    with _connect(db_path) as conn:
        dataset = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?", (dataset_id,)).fetchone()
        acks = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ?", (dataset_id,)).fetchall()
    version = (dataset["current_contract_version_id"]
               if dataset else None)
    active = [ack for ack in acks
              if _ack_status(ack, version, now_iso) == "active"]
    for group in groups:
        if group["acknowledged"]:
            continue
        for ack in active:
            if (ack["column_name"] or "") != (group["column"] or ""):
                continue
            if ack["rule"] != group["rule"]:
                continue
            if ack["value"] is not None and \
                    ack["value"] != group["value"]:
                continue
            if ack["group_value"] is not None and \
                    ack["group_value"] != group["group_value"]:
                continue
            group["acknowledged"] = True
            break
    return latest["id"], groups, truncated
