"""Provisional acknowledgement adjust action (track TY).

Extracted from ack_provisional.py: the owner action that
replaces provisional recorded guards with explicit values and
confirms them in the same action. The resident module keeps a
thin wrapper under the original name, so the wrapper stays the
function's module home and every re-export hop binds the same
object as before; patch the body here, in this module.

Every collaborator is resolved through the ack_provisional
module object at call time (the import at the bottom of this
file; do not move it), so patching a collaborator on
ack_provisional, the ceiling and deviation bound limits, the
numeric aggregate rule set, the provisional lookup, the
snapshot history recorder, the audit writer, the connection
factory, or the time module governs this body exactly as it
did when the body lived there. Patching
ack_provisional.adjust_backfill_acknowledgement replaces only
the wrapper binding and does not reach this body.

The body pickles under this module's path; pickles naming the
old ack_provisional path resolve to the wrapper, which
delegates here. No application module uses pickle at runtime.
"""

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
        or ceiling > _provisional_module.MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{_provisional_module.MAX_ACK_CEILING:,}."
        )
    parsed_bound = None
    if deviation_bound is not None:
        parsed_bound = _provisional_module._decimal_or_none(deviation_bound)
        if (
            parsed_bound is None
            or parsed_bound <= 0
            or parsed_bound > _provisional_module.MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The deviation bound must be a number above 0 "
                "and at most "
                f"{_provisional_module._decimal_text(_provisional_module.MAX_ACK_DEVIATION_BOUND)}."
            )
    now_iso = (now or _provisional_module.timeutil.utc_now()).isoformat()
    with _provisional_module._connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_module._provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        if (
            parsed_bound is not None
            and ack["rule"] not in _provisional_module.NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound "
                "to adjust."
            )
        new_ceiling = (
            ceiling if ceiling is not None else ack["ceiling"]
        )
        new_bound = (
            _provisional_module._decimal_text(parsed_bound)
            if parsed_bound is not None
            else ack["deviation_bound"]
        )
        per_group = _provisional_module._parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        bounds_by_group = ack["deviation_bounds_by_group"]
        if parsed_bound is not None and per_group:
            # The adjusted bound caps every group but never
            # raises one: a group recorded tighter than the
            # adjusted value keeps its tighter bound, so
            # adjusting cannot silently loosen any group.
            bounds_by_group = _provisional_module._deviation_bounds_by_group_text({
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
        _provisional_module._record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_adjusted", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _provisional_module._audit(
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

# Resolved through the resident module at call time so its
# patch seams govern this body; the import sits after the
# function definitions because ack_provisional imports this
# module while it is still initializing. Do not move it.
import ack_provisional as _provisional_module
