"""Warning acknowledgement ceilings (track FR acks split).

Extracted verbatim from acks.py: raising growth ceilings and
deviation bounds, claiming and consuming next-delivery
acknowledgements, and renewing 30-day acknowledgements. acks
re-exports every name here so existing callers are unchanged;
patch them in this module, the canonical home. Leaf module:
imports ack_core, ack_matcher, audit, timeutil, and the
standard library only.
"""

from datetime import timedelta

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
MAX_ACK_CEILING = _ack_core_module.MAX_ACK_CEILING
MAX_ACK_DEVIATION_BOUND = _ack_core_module.MAX_ACK_DEVIATION_BOUND
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_owned_dataset = _ack_core_module._owned_dataset
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)
_utc_now = _ack_core_module._utc_now

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active


def raise_acknowledgement_ceiling(
    db_path, ack_id, dataset_id, user_id, ceiling, now=None
):
    """Raise one active acknowledgement's growth ceiling, or set
    one explicitly on a legacy acknowledgement before its
    backfill delivery. Owner only. Returns (True, None) or
    (False, plain_error). Audit-logged with counts only."""
    if (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    now_iso = (now or timeutil.utc_now()).isoformat()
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
            return False, "That acknowledgement is no longer active."
        current = ack["ceiling"]
        if current is not None and ceiling <= current:
            return False, (
                f"The ceiling is already {current:,}. Enter a "
                "larger number to raise it."
            )
        fully_bounded = (
            ack["rule"] not in NUMERIC_AGGREGATE_RULES
            or ack["deviation_bound"] is not None
        )
        conn.execute(
            "UPDATE warning_acknowledgements SET ceiling = ?,"
            " backfill_declined_at = NULL,"
            " review_deadline_at = CASE WHEN ?"
            "   THEN NULL ELSE review_deadline_at END,"
            " review_warned_at = CASE WHEN ?"
            "   THEN NULL ELSE review_warned_at END,"
            " review_paused_alerted_at = CASE WHEN ?"
            "   THEN NULL ELSE review_paused_alerted_at END,"
            " review_snoozed_at = CASE WHEN ?"
            "   THEN NULL ELSE review_snoozed_at END,"
            " review_snooze_reason = CASE WHEN ?"
            "   THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                ceiling,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_ceiling_raised",
            "Warning acknowledgement ceiling raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=current,
            ceiling=ceiling,
        )
        return True, None


def raise_acknowledgement_deviation_bound(
    db_path, ack_id, dataset_id, user_id, bound, now=None
):
    """Raise one active acknowledgement's deviation bound. Owner
    only. Returns (True, None) or (False, plain_error). The raise
    is audit-logged with the bounds the owner set."""
    parsed = _decimal_or_none(bound)
    if (
        parsed is None
        or parsed <= 0
        or parsed > MAX_ACK_DEVIATION_BOUND
    ):
        return False, (
            "The deviation bound must be a number above 0 and at "
            f"most {_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
        )
    now_iso = (now or timeutil.utc_now()).isoformat()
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
            return False, "That acknowledgement is no longer active."
        current = _decimal_or_none(ack["deviation_bound"])
        if current is None and ack["rule"] not in (
            NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound to "
                "raise."
            )
        if current is not None and parsed <= current:
            return False, (
                f"The deviation bound is already "
                f"{_decimal_text(current)}. Enter a larger number "
                "to raise it."
            )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        if per_group:
            per_group = {
                name: (observed, max(bound, parsed))
                for name, (observed, bound) in per_group.items()
            }
        fully_bounded = ack["ceiling"] is not None
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET deviation_bound = ?,"
            "     deviation_bounds_by_group = ?,"
            "     backfill_declined_at = NULL,"
            "     review_deadline_at = CASE WHEN ?"
            "       THEN NULL ELSE review_deadline_at END,"
            "     review_warned_at = CASE WHEN ?"
            "       THEN NULL ELSE review_warned_at END,"
            "     review_paused_alerted_at = CASE WHEN ?"
            "       THEN NULL ELSE review_paused_alerted_at END,"
            "     review_snoozed_at = CASE WHEN ?"
            "       THEN NULL ELSE review_snoozed_at END,"
            "     review_snooze_reason = CASE WHEN ?"
            "       THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                _decimal_text(parsed),
                (
                    _deviation_bounds_by_group_text(per_group)
                    if per_group
                    else ack["deviation_bounds_by_group"]
                ),
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_deviation_bound_raised",
            "Warning acknowledgement deviation bound raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_deviation_bound=(
                _decimal_text(current)
                if current is not None else None
            ),
            deviation_bound=_decimal_text(parsed),
        )
        return True, None


def claim_next_delivery_acknowledgements(db_path, ack_ids):
    """Atomically claim next-delivery acknowledgements for the
    delivery being validated. Returns the ids this delivery won;
    a concurrent delivery that loses the claim does not get the
    benefit. The run id is attached after the run is saved."""
    claimed = []
    if not ack_ids:
        return claimed
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            cur = conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_at = ?"
                " WHERE id = ? AND consumed_at IS NULL"
                " AND revoked_at IS NULL"
                " AND scope = 'next_delivery'",
                (_utc_now(), ack_id),
            )
            if cur.rowcount:
                claimed.append(ack_id)
    return claimed


def consume_next_delivery_acknowledgements(db_path, ack_ids, run_id):
    """Attach the claiming delivery's run id to claimed
    next-delivery acknowledgements and audit the consumption
    (metadata only: acknowledgement and run ids)."""
    if not ack_ids:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            ack = conn.execute(
                "SELECT a.dataset_id, d.user_id, d.workspace_id"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ? AND a.consumed_run_id IS NULL"
                " AND a.scope = 'next_delivery'",
                (ack_id,),
            ).fetchone()
            if ack is None:
                continue
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_run_id = ? WHERE id = ?",
                (run_id, ack_id),
            )
            _audit(
                conn,
                "warning_acknowledgement_consumed",
                "Next-delivery warning acknowledgement consumed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
            )


def renew_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Extend an active 30-day acknowledgement by 30 more days
    from now, so an expiry alert is actionable before the warning
    floods back. Clears the expiry alert markers so the new
    expiry warns again. Owner only, audit-logged. Returns
    (True, None) or (False, plain_error)."""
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
            return False, "That acknowledgement is no longer active."
        if ack["scope"] != "days_30":
            return False, (
                "Only 30-day acknowledgements can be renewed. "
                "Revoke and acknowledge again to change the scope."
            )
        expires_at = (now_dt + timedelta(days=30)).isoformat()
        conn.execute(
            "UPDATE warning_acknowledgements SET expires_at = ?,"
            " expiry_alerted_at = NULL, expired_alerted_at = NULL"
            " WHERE id = ?",
            (expires_at, ack_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_renewed",
            "Warning acknowledgement renewed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=ack["scope"],
        )
        return True, None
