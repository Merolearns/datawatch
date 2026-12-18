"""Ack matcher section helpers (track JE).

Extracted from ack_matcher.py: acknowledgement entry build,
deviation guard, aggregate-cap split, and refill queue
ordering. ack_matcher re-exports every name here; patch them
in this module. Leaf module: imports ack_core and the
standard library only.
"""

from decimal import Decimal, localcontext

import ack_core as _ack_core_module
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)


def _ack_entry(ack):
    # Whole-file acknowledgements store an empty column; their
    # violations carry no column at all.
    column = ack["column_name"] or None
    entry = {
        "id": ack["id"],
        "column": column,
        "rule": ack["rule"],
        "value": ack["value"],
        "group": ack.get("group_value"),
        "group_by": (
            ack["column_name"]
            if ack.get("group_value") is not None else None
        ),
        "rule_fingerprint": ack.get("rule_fingerprint"),
        "ceiling": ack.get("ceiling"),
        "observed_count": ack.get("observed_count"),
        "deviation_bound": ack.get("deviation_bound"),
        "observed_deviation": ack.get("observed_deviation"),
        "deviation_bounds_by_group": (
            _parse_deviation_bounds_by_group(
                ack.get("deviation_bounds_by_group")
            )
        ),
        "materiality_percent": ack.get(
            "materiality_percent"
        ),
        "legacy": (
            ack.get("ceiling") is None
            or ack.get("observed_count") is None
            or (
                ack["rule"] in NUMERIC_AGGREGATE_RULES
                and ack.get("deviation_bound") is None
            )
        ),
        "backfill_deviations": {},
        "provisional": bool(ack.get("provisional")),
        "refill_credited_at": ack.get("last_refill_at") or "",
        "ack_created_at": ack.get("created_at") or "",
        "matched": 0,
        "excess_reasons": {},
        # Every guard that demonstrably fired on an excess
        # warning; excess_reasons keeps the single
        # precedence winner for the counters, guard_reasons
        # discloses the rest so simultaneous violations
        # are not hidden behind the winner.
        "guard_reasons": {},
    }
    return entry


def _deviation_fired(entry, group, deviation, expected):
    deviation_fired = False
    bound = _decimal_or_none(entry["deviation_bound"])
    observed = _decimal_or_none(
        entry["observed_deviation"]
    )
    per_group = entry["deviation_bounds_by_group"]
    if per_group and group is not None:
        if group in per_group:
            observed, bound = per_group[group]
        else:
            # Never observed when acknowledged: the
            # floor bound only, either direction.
            observed, bound = Decimal(0), ACK_DEVIATION_FLOOR
    materiality = _decimal_or_none(
        entry["materiality_percent"]
    )
    expected_total = _decimal_or_none(expected)
    if (
        bound is not None
        and materiality is not None
        and expected_total is not None
    ):
        with localcontext() as context:
            context.prec = 60
            material = (
                abs(expected_total) * materiality / 100
            )
        bound = max(bound, material)
    if bound is not None:
        delivered = _decimal_or_none(deviation)
        sign_flip = (
            delivered is not None
            and observed not in (None, Decimal(0))
            and delivered != 0
            and (delivered < 0) != (observed < 0)
        )
        # A non-numeric failure (missing group, blank
        # total) under an acknowledgement that reviewed
        # no amount is the same failure mode the owner
        # accepted; under one that reviewed an amount it
        # is a mode change and counts again.
        same_non_numeric = (
            delivered is None
            and observed == Decimal(0)
        )
        if not same_non_numeric and (
            delivered is None
            or abs(delivered) > bound
            or sign_flip
        ):
            deviation_fired = True
    return deviation_fired


def _split_cap(amount, weights):
    total_weight = sum(weights.values())
    if amount <= 0 or total_weight <= 0:
        return {ack_id: 0 for ack_id in weights}
    shares = {}
    remainders = []
    for ack_id, weight in weights.items():
        exact = amount * weight
        shares[ack_id] = exact // total_weight
        remainders.append(
            (exact % total_weight, ack_id)
        )
    leftover = amount - sum(shares.values())
    for _remainder, ack_id in sorted(
        remainders, reverse=True
    )[:leftover]:
        shares[ack_id] += 1
    return shares


def _slot_queue(ack_info, slot_queue_times):
    # Sleeper floor: a never-credited
    # acknowledgement queues by creation time,
    # but not ahead of the current credit
    # cycle, so an old sleeper cannot jump
    # past everyone credited since it was made.
    credited_stamps = [
        info["refill_credited_at"]
        for info in ack_info.values()
        if info.get("refill_credited_at")
    ]
    sleeper_floor = (
        min(credited_stamps)
        if credited_stamps else ""
    )
    slot_times = {}
    for info in ack_info.values():
        slot = (info["column"], info["rule"])
        stamp = (
            info.get("refill_credited_at")
            or max(
                info.get("ack_created_at") or "",
                sleeper_floor,
            )
        )
        if stamp > slot_times.get(slot, ""):
            slot_times[slot] = stamp
    # Persisted slot clock: monotonic across
    # member removal and reactivation.
    for slot, stamp in (
        slot_queue_times or {}
    ).items():
        if stamp > slot_times.get(slot, ""):
            slot_times[slot] = stamp

    slot_credited = {}
    for info in ack_info.values():
        slot = (info["column"], info["rule"])
        if info.get("refill_credited_at"):
            slot_credited[slot] = True
    for slot in (slot_queue_times or {}):
        slot_credited[slot] = True
    return slot_times, slot_credited
