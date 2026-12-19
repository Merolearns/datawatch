"""Acknowledgement deviation bounds (track LB).

Extracted verbatim from ack_core.py; ack_core re-exports every
name here so existing callers are unchanged. Leaf module:
imports the standard library only; never imports ack_core,
acks, or store. Patch constants and helpers here, not on
ack_core, when a test needs to change behavior.
"""

import json
from decimal import Decimal, InvalidOperation, localcontext


# Deviation bound: acknowledging a numeric aggregate warning
# (sum, balance, total band, group sum) records how far the
# total sat from expected. A later delivery whose deviation
# exceeds the greater of twice the observed deviation or the
# observed deviation plus one unit is not acknowledged for
# that rule: a cent accepted is not a fortune accepted, and a
# shortfall accepted is not a surplus accepted either, so a
# sign flip counts again. A
# failure with no numeric deviation (blank or disagreeing
# total column, missing group) records an observed deviation
# of zero, so a later numeric deviation over one unit, or a
# later no-deviation failure under a numeric acknowledgement,
# resurfaces instead of hiding under a different failure mode.
ACK_DEVIATION_MULTIPLIER = 2
ACK_DEVIATION_FLOOR = Decimal("1")
NUMERIC_AGGREGATE_RULES = frozenset((
    "sum_equals", "balance", "total_band", "group_sum_equals",
))


def _decimal_or_none(value):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _decimal_text(number):
    if not number:
        return "0"
    return format(number.normalize(), "f")


def ack_deviation_bound_for(observed_deviation):
    return max(
        ACK_DEVIATION_MULTIPLIER * observed_deviation,
        observed_deviation + ACK_DEVIATION_FLOOR,
    )


def _parse_deviation_bounds_by_group(raw):
    """{group: (observed Decimal, bound Decimal)} from stored
    JSON, or {} when absent or unreadable. Unreadable storage
    falls back to the whole-rule bound, never to no bound."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for group, entry in data.items():
        if not isinstance(entry, dict):
            continue
        observed = _decimal_or_none(entry.get("observed"))
        bound = _decimal_or_none(entry.get("bound"))
        if observed is not None and bound is not None:
            result[str(group)] = (observed, bound)
    return result


def _deviation_bounds_by_group_text(bounds):
    return json.dumps({
        group: {
            "observed": _decimal_text(observed),
            "bound": _decimal_text(bound),
        }
        for group, (observed, bound) in sorted(bounds.items())
    })


def ack_aggregate_deviation_cap_for(owner_cap, acknowledgements):
    """Effective dataset cap on total acknowledged absolute
    deviation in one delivery, as a Decimal or None.

    An owner-set cap wins and bounds every numeric aggregate
    acknowledgement, legacy ones included. Unset, the cap
    derives from the deviation bounds in force: four fifths
    of their total across several acknowledgements, so the
    total budget is below the sum of individual maxima and
    the cap can actually bind when every acknowledgement is
    near its bound at once. A
    whole-rule group-sum acknowledgement contributes the sum
    of its per-group bounds. One acknowledgement keeps its own
    bound. None means no cap applies: no numeric aggregate
    acknowledgement is in force, or one predates the deviation
    guard, so a derived cap never silently bounds a legacy
    acknowledgement promised unlimited.
    """
    parsed_owner = _decimal_or_none(owner_cap)
    if parsed_owner is not None:
        return parsed_owner
    numeric = [
        ack for ack in acknowledgements
        if ack.get("rule") in NUMERIC_AGGREGATE_RULES
    ]
    if not numeric:
        return None
    if any(
        _decimal_or_none(ack.get("deviation_bound")) is None
        for ack in numeric
    ):
        return None
    if any(
        _decimal_or_none(ack.get("materiality_percent"))
        is not None
        for ack in numeric
    ):
        # A materiality percentage widens a bound by the
        # expected total, which varies per delivery, so no
        # fixed derived cap can honor it; bounding that set
        # takes an owner-set cap.
        return None
    total = Decimal(0)
    for ack in numeric:
        per_group = _parse_deviation_bounds_by_group(
            ack.get("deviation_bounds_by_group")
        )
        if per_group:
            total += sum(
                (bound for _observed, bound in per_group.values()),
                Decimal(0),
            )
        else:
            total += _decimal_or_none(ack["deviation_bound"])
    if len(numeric) == 1:
        # One acknowledgement keeps its own bound (or the sum
        # of its per-group bounds); the aggregate budget only
        # shares across several acknowledgements.
        return total
    with localcontext() as context:
        context.prec = 60
        return total * Decimal(4) / Decimal(5)
