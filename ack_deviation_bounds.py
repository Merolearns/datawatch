"""Deviation bounds for warning acknowledgement creation
(track OE).

The deviation bound computation for numeric aggregate
rules, extracted from ack_create_sections.py.
ack_create_sections re-exports the name so every existing
caller is unchanged; patch it in this module, the
canonical home. Leaf module: imports ack_core and the
standard library only; never imports ack_create_sections,
ack_create, acks, or store.
"""

from decimal import Decimal

import ack_core as _ack_core_module
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for


def _ack_deviation_bounds(
    conn, latest_id, column_name, rule, group, rule_fingerprint,
):
    """Deviation bound for numeric aggregate rules from the
    reviewed run. Returns (observed_deviation,
    deviation_bound, deviation_bounds_by_group)."""
    # Deviation bound for numeric aggregate rules: the largest
    # deviation on the reviewed run, or zero when the failure
    # carried no numeric distance. The retained list is
    # capped, but aggregate rules fire once per rule or group,
    # so their deviations are never crowded out by row volume
    # in practice; a truncated list understates at worst and
    # the bound headroom plus raise control cover it.
    observed_deviation = None
    deviation_bound = None
    deviation_bounds_by_group = None
    if rule in NUMERIC_AGGREGATE_RULES:
        if group is not None:
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ? AND rule = ?"
                " AND severity = 'warning'"
                " AND group_by = ? AND group_value = ?"
                " AND (? IS NULL OR rule_fingerprint = ?)"
                " AND deviation IS NOT NULL",
                (
                    latest_id, rule, column_name, group,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
        else:
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ?"
                " AND (column_name = ?"
                "      OR (? = '' AND column_name IS NULL))"
                " AND rule = ? AND severity = 'warning'"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest_id, column_name, column_name, rule,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
        deviations = [
            number for number in (
                _decimal_or_none(row["deviation"])
                for row in deviation_rows
            ) if number is not None
        ]
        observed_deviation = max(
            deviations, key=abs, default=Decimal(0)
        )
        deviation_bound = ack_deviation_bound_for(
            abs(observed_deviation)
        )
        if group is None and rule == "group_sum_equals":
            # Group failures attribute to different columns
            # (summed, subtotal, group-by), so read every
            # warning this rule fired on the reviewed run.
            deviation_rows = conn.execute(
                "SELECT deviation, group_value FROM violations"
                " WHERE run_id = ? AND rule = ?"
                " AND severity = 'warning'"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest_id, rule,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchall()
            deviations = [
                number for number in (
                    _decimal_or_none(row["deviation"])
                    for row in deviation_rows
                ) if number is not None
            ]
            observed_deviation = max(
                deviations, key=abs, default=Decimal(0)
            )
            deviation_bound = ack_deviation_bound_for(
                abs(observed_deviation)
            )
            # Per-group bounds: each observed group keeps its
            # own accepted deviation. A group that only
            # failed without a numeric deviation records
            # zero, like the whole-rule case. Groups never
            # observed get the floor bound only at match
            # time, so one group's fortune never funds
            # another group's.
            per_group = {}
            for dev_row in deviation_rows:
                name = dev_row["group_value"]
                if name is None:
                    continue
                number = _decimal_or_none(
                    dev_row["deviation"]
                )
                current = per_group.get(name)
                if current is None or (
                    number is not None
                    and abs(number) > abs(current)
                ):
                    per_group[name] = (
                        number if number is not None
                        else Decimal(0)
                    )
            deviation_bounds_by_group = {
                name: (
                    observed,
                    ack_deviation_bound_for(abs(observed)),
                )
                for name, observed in per_group.items()
            }
    return (
        observed_deviation, deviation_bound,
        deviation_bounds_by_group,
    )
