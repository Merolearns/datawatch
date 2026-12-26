"""Provisional acknowledgement owner actions (track IA).

Extracted verbatim from ack_lifecycle.py: confirming, adjusting,
or rolling back provisional recorded guards, with the shared
provisional lookup. ack_lifecycle re-exports every name here so
existing callers are unchanged; patch them in this module, the
canonical home. Leaf module: imports ack_core, ack_matcher,
ack_review, audit, timeutil, and the standard library only.

Track QB: the shared provisional lookup and the confirm action
moved to ack_provisional_confirm.py and are re-exported here;
patch them in that module, their canonical home. The resident
adjust and rollback actions call the re-exported lookup, the
identical object.

Track TY: the adjust action moved to
ack_provisional_adjust.py behind a thin wrapper below, which
keeps this module as the function's module home; patch the
body in ack_provisional_adjust. The wrapper delegates through
the leaf module object, and the leaf resolves every
collaborator through this module at call time, so this
module's bindings stay the patch seams for the body exactly
as before. The rollback action stays resident here.
"""

import audit as _audit_module
import timeutil

_audit = _audit_module._audit

import ack_core as _ack_core_module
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
_owned_dataset = _ack_core_module._owned_dataset
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active

import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)

import ack_provisional_confirm as _ack_provisional_confirm_module
_provisional_ack = _ack_provisional_confirm_module._provisional_ack
confirm_backfill_acknowledgement = (
    _ack_provisional_confirm_module.confirm_backfill_acknowledgement
)

import ack_provisional_adjust as _ack_provisional_adjust_module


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
    return _ack_provisional_adjust_module.adjust_backfill_acknowledgement(
        db_path, ack_id, dataset_id, user_id,
        ceiling=ceiling, deviation_bound=deviation_bound,
        now=now,
    )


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

