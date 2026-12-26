"""Ack matcher finalize deviation-cap pass (track RU).

Sectioned out of ack_matcher_finalize.py: the aggregate
deviation-cap phase of the finalize pass, moved verbatim.
It runs after the count-cap phase: demote the credited
warnings with the largest absolute deviations until the
total fits the deviation cap, then refill the freed
count-cap headroom from the aggregate-excess warnings
whose deviation still fits, disclosing the deviation
guard for any candidate skipped on deviation grounds.
It reads the matcher state off the FinalizeState object
and demotes or promotes keys through the finalize tally
callback, exactly as the count-cap phase does, so the
FinalizeState tally-attribute protocol and behavior are
unchanged. ack_matcher_finalize re-exports the name
identically; patch it in this module, the canonical
home. The refill phase at the tail of the pass lives
in ack_matcher_deviation_refill (track TU),
re-exported here identically; patch it in that
module, its canonical home. Leaf module: imports
ack_matcher_deviation_refill and the standard
library only; it never imports
ack_matcher_finalize or ack_matcher.
"""

from decimal import Decimal

from ack_matcher_deviation_refill import (  # noqa: F401
    refill_deviation_headroom,
)


def apply_aggregate_deviation_cap(
    state, tally, demoted, promoted, promoted_counts,
):
    """Enforce the aggregate deviation cap over the
    credited warnings, then refill freed count-cap
    headroom. Mutates demoted and promoted in place."""
    ack_info = state.ack_info
    credited_keys = state.credited_keys
    deviation_by_key = state.deviation_by_key
    aggregate_deviation_cap = state.aggregate_deviation_cap
    # Credited numeric warnings after the count-cap
    # pass, with the deviation each carries. Demote
    # the largest absolute deviations first until the
    # total fits, so the biggest accepted deviation
    # resurfaces before smaller ones and attribution
    # never depends on validation order.
    demoted_counts = {}
    for key in demoted:
        demoted_counts[key] = (
            demoted_counts.get(key, 0) + 1
        )
    remaining_deviations = {
        key: list(entries)
        for key, entries in deviation_by_key.items()
    }

    def take_deviation(key, ack_id=None):
        entries = remaining_deviations.get(key, [])
        for index, (owner, amount) in enumerate(
            entries
        ):
            if ack_id is None or owner == ack_id:
                del entries[index]
                return owner, amount
        return None

    credited_deviations = []
    for ack_id, keys in credited_keys.items():
        for key in keys:
            if demoted_counts.get(key):
                demoted_counts[key] -= 1
                take_deviation(key, ack_id)
                continue
            taken = take_deviation(key, ack_id)
            if taken is not None:
                credited_deviations.append(
                    (key, ack_id, taken[1])
                )
    for key in promoted:
        taken = take_deviation(key)
        if taken is not None:
            credited_deviations.append(
                (key, taken[0], taken[1])
            )
    total = sum(
        (amount for _k, _a, amount
         in credited_deviations),
        Decimal(0),
    )
    if total > aggregate_deviation_cap:
        credited_deviations.sort(
            key=lambda item: (
                -item[2], str(item[0]), item[1]
            )
        )
        for key, ack_id, amount in credited_deviations:
            if total <= aggregate_deviation_cap:
                break
            total -= amount
            if key in promoted:
                # Promoted by the count cap, demoted
                # by deviation: net no engine move,
                # one excess warning under the
                # deviation reason. The aggregate cap
                # also fired on it while streaming, so
                # disclose both guards.
                promoted.remove(key)
                guards = ack_info[ack_id][
                    "guard_reasons"
                ]
                guards["aggregate_cap"] = (
                    guards.get("aggregate_cap", 0) + 1
                )
            else:
                demoted.append(key)
            tally(
                ack_id,
                "aggregate_deviation_cap",
                1,
            )
    # Refill: deviation demotion frees count-cap
    # headroom; the refill phase lives in
    # ack_matcher_deviation_refill and runs here, at
    # the exact original position.
    refill_deviation_headroom(
        state, tally, demoted, promoted,
        promoted_counts, total, remaining_deviations,
    )
