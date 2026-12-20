"""Warning acknowledgement matcher (track FL acks split).

Extracted verbatim from acks.py: which acknowledgements are in
force for a run, and the matcher that applies them to a delivery's
warnings. acks re-exports every name here so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_active, ack_core,
ack_matcher_count_cap, ack_matcher_finalize,
ack_matcher_sections, and the standard library only.
"""

from decimal import Decimal

import ack_core as _ack_core_module
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)

# Track HO: status and active-set helpers live in ack_active;
# re-exported here identically. Patch them in ack_active.
from ack_matcher_sections import (  # noqa: E402,F401
    _ack_entry,
    _deviation_fired,
    _slot_queue,
    _split_cap,
)
from ack_active import (  # noqa: E402,F401
    _ack_is_active,
    _ack_status,
    active_warning_acknowledgements,
)

# Track MP: the finalize pass lives in
# ack_matcher_finalize; re-exported here identically.
# Patch it in ack_matcher_finalize.
from ack_matcher_finalize import (  # noqa: E402,F401
    FinalizeState,
    finalize_matcher,
)

# Track NE: the finalize count-cap phase lives in
# ack_matcher_count_cap; re-exported here identically.
# Patch it in ack_matcher_count_cap.
from ack_matcher_count_cap import (  # noqa: E402,F401
    apply_aggregate_cap,
)


def warning_acknowledgement_matcher(
    acknowledgements, aggregate_cap=None,
    aggregate_deviation_cap=None, slot_queue_times=None,
):
    """Engine matcher (column, rule, value, group, group_by) ->
    bool. A value-specific acknowledgement matches only that exact
    value; a value-free one matches every value for the column and
    rule. A per-group acknowledgement matches that named group's
    warnings under the grouped rule however they are attributed,
    and no other group's.

    Growth guard: each acknowledgement covers up to its ceiling of
    matching warnings in one delivery, in the order validation
    reports them. Matches past the ceiling return False, so they
    count as ordinary unacknowledged warnings for that run, and
    are tallied on matcher.excess for disclosure. A NULL ceiling
    (acknowledgements made before the guard) is unlimited. One
    matcher serves one validation; counts never carry across runs.

    Two more guards share the excess tally, each tallied apart so
    disclosure can name the guard that fired. Deviation bound: a
    numeric aggregate acknowledgement covers only deviations up
    to its bound; a larger deviation, or a failure with no
    numeric deviation under a bounded acknowledgement, counts
    again. Aggregate cap: total acknowledged warnings in the
    delivery stop at the dataset cap, so many per-group
    ceilings cannot multiply into unbounded cover. Streaming
    credits in validation order, then finalize() reassigns cap
    credit fairly: each acknowledgement's reviewed volume is
    reserved first and shared headroom is split in proportion
    to growth past reviewed volume, so excess is attributed to
    the acknowledgements that grew, independent of row or rule
    order. Each excess warning carries exactly one reason:
    ceiling, then deviation, then aggregate cap, then the
    aggregate deviation cap, in that precedence.
    Per-acknowledgement reasons land on
    ack_info[id]["excess_reasons"]. The aggregate deviation
    cap bounds total acknowledged absolute deviation across
    numeric aggregate acknowledgements; finalize() demotes
    the largest credited deviations first, so attribution does
    not depend on validation order. Excess from an
    acknowledgement whose backfilled guards are still
    provisional is tallied apart, so alert and run wording can
    say the limits are provisional.

    A whole-rule group-sum acknowledgement with per-group
    bounds judges each group against its own bound; a group
    never observed when the acknowledgement was made gets the
    floor bound only. An owner-set materiality percentage of
    the expected total widens the bound when it is larger.
    Legacy acknowledgements (no ceiling, or a numeric rule
    with no deviation bound) match unlimited on this delivery
    and record what they matched on ack_info, so the caller
    can backfill the standard guards for the next delivery.
    """
    groups = {}
    group_entries = {}
    ack_info = {}
    for ack in acknowledgements:
        entry = _ack_entry(ack)
        if entry["group"] is not None:
            group_entries.setdefault(
                (entry["group_by"], ack["rule"], entry["group"]), []
            ).append(entry)
        else:
            groups.setdefault((entry["column"], ack["rule"]), []).append(entry)
        ack_info[ack["id"]] = entry

    credited_keys = {}
    aggregate_excess_keys = {}
    # Absolute deviation per candidate key, for the aggregate
    # deviation cap finalize pass.
    deviation_by_key = {}

    def _excess(entry, reason, key=None, also=()):
        matches.excess += 1
        matches.excess_by_ack[entry["id"]] = (
            matches.excess_by_ack.get(entry["id"], 0) + 1
        )
        reasons = entry["excess_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
        guards = entry["guard_reasons"]
        for fired in (reason, *also):
            guards[fired] = guards.get(fired, 0) + 1
        if entry.get("provisional"):
            matches.provisional_excess += 1
        if reason == "aggregate_cap":
            matches.aggregate_excess += 1
            if key is not None:
                aggregate_excess_keys.setdefault(
                    entry["id"], []
                ).append(key)
        elif reason == "deviation":
            matches.deviation_excess += 1
        elif reason == "aggregate_deviation_cap":
            matches.aggregate_deviation_excess += 1
        return False

    def matches(
        column, rule, value, group=None, group_by=None,
        rule_fingerprint=None, deviation=None, row=None,
        expected=None,
    ):
        candidates = list(groups.get((column, rule), ()))
        if group is not None:
            candidates += group_entries.get((group_by, rule, group), ())
        for entry in candidates:
            if (
                entry["rule_fingerprint"] is not None
                and entry["rule_fingerprint"] != rule_fingerprint
            ):
                continue
            if entry["value"] is not None and entry["value"] != value:
                continue
            entry["matched"] += 1
            if entry["legacy"]:
                delivered_now = _decimal_or_none(deviation)
                key_group = group
                current = entry["backfill_deviations"].get(
                    key_group
                )
                if current is None or (
                    delivered_now is not None
                    and (
                        current is None
                        or abs(delivered_now) > abs(current)
                    )
                ):
                    entry["backfill_deviations"][key_group] = (
                        delivered_now
                        if delivered_now is not None
                        else Decimal(0)
                    )
            ceiling = entry["ceiling"]
            ceiling_fired = (
                ceiling is not None
                and entry["matched"] > ceiling
            )
            deviation_fired = _deviation_fired(
                entry, group, deviation, expected
            )
            aggregate_full = (
                aggregate_cap is not None
                and matches.acknowledged_total >= aggregate_cap
            )
            if ceiling_fired or deviation_fired:
                also = []
                if ceiling_fired and deviation_fired:
                    also.append("deviation")
                if aggregate_full:
                    also.append("aggregate_cap")
                return _excess(
                    entry,
                    "ceiling" if ceiling_fired else "deviation",
                    also=also,
                )
            key = (column, rule, group, group_by, row)
            delivered_abs = _decimal_or_none(deviation)
            if delivered_abs is not None:
                deviation_by_key.setdefault(key, []).append(
                    (entry["id"], abs(delivered_abs))
                )
            if aggregate_full:
                return _excess(entry, "aggregate_cap", key)
            matches.acknowledged_total += 1
            if (
                aggregate_cap is not None
                or aggregate_deviation_cap is not None
            ):
                credited_keys.setdefault(entry["id"], []).append(
                    key
                )
            return True
        return False

    _finalize_state = FinalizeState(
        matches, ack_info, credited_keys,
        aggregate_excess_keys, deviation_by_key,
        aggregate_cap, aggregate_deviation_cap,
        slot_queue_times,
    )

    def finalize():
        # Patch seam: this wrapper resolves finalize_matcher
        # through ack_matcher globals, so patching
        # ack_matcher.finalize_matcher intercepts finalize;
        # patching the leaf name does not.
        return finalize_matcher(_finalize_state)

    matches.finalize = finalize
    matches.refill_credited = []
    matches._finalized = False
    matches.excess = 0
    matches.excess_by_ack = {}
    matches.aggregate_excess = 0
    matches.deviation_excess = 0
    matches.aggregate_deviation_excess = 0
    matches.provisional_excess = 0
    matches.aggregate_cap = aggregate_cap
    matches.aggregate_deviation_cap = (
        _decimal_text(aggregate_deviation_cap)
        if aggregate_deviation_cap is not None else None
    )
    matches.acknowledged_total = 0
    matches.ack_info = ack_info
    return matches
