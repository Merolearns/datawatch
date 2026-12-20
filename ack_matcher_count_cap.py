"""Ack matcher finalize count-cap pass (track NE).

Sectioned out of ack_matcher_finalize.py: the aggregate
count-cap fair reassignment phase of the finalize pass,
moved verbatim. It reads the credited and excess tables
off the FinalizeState object, demotes or promotes keys
through the finalize tally callback, and records
per-acknowledgement promotion counts in the shared dict
the deviation phase reads, so the FinalizeState contract
and behavior are unchanged. ack_matcher_finalize
re-exports the name identically; patch it in this module,
the canonical home. Leaf module: imports
ack_matcher_sections and the standard library only; it
never imports ack_matcher_finalize or ack_matcher.
"""

from ack_matcher_sections import _split_cap


def apply_aggregate_cap(
    state, tally, demoted, promoted, promoted_counts,
):
    """Reassign aggregate count-cap credit fairly:
    reserve each acknowledgement's reviewed volume first,
    split shared headroom in proportion to growth past
    reviewed volume, then demote or promote keys to each
    quota through the tally callback. Mutates demoted,
    promoted, and promoted_counts in place."""
    ack_info = state.ack_info
    credited_keys = state.credited_keys
    aggregate_excess_keys = state.aggregate_excess_keys
    aggregate_cap = state.aggregate_cap
    candidates = {}
    for ack_id in ack_info:
        credited = len(credited_keys.get(ack_id, ()))
        excess = len(
            aggregate_excess_keys.get(ack_id, ())
        )
        if credited or excess:
            candidates[ack_id] = credited + excess
    if sum(candidates.values()) > aggregate_cap:
        reserves = {}
        for ack_id, total in candidates.items():
            observed = ack_info[ack_id]["observed_count"]
            reserves[ack_id] = (
                total if observed is None
                else min(total, observed)
            )

        if sum(reserves.values()) <= aggregate_cap:
            growth = {
                ack_id: (
                    candidates[ack_id]
                    - reserves[ack_id]
                )
                for ack_id in candidates
            }
            extra = _split_cap(
                aggregate_cap
                - sum(reserves.values()),
                growth,
            )
            quotas = {
                ack_id: (
                    reserves[ack_id] + extra[ack_id]
                )
                for ack_id in candidates
            }
        else:
            quotas = _split_cap(aggregate_cap, reserves)
        for ack_id, quota in quotas.items():
            credited = credited_keys.get(ack_id, [])
            excess_keys = aggregate_excess_keys.get(
                ack_id, []
            )
            if len(credited) > quota:
                move = credited[quota:]
                demoted.extend(move)
                tally(
                    ack_id, "aggregate_cap", len(move)
                )
            elif quota > len(credited):
                move = excess_keys[
                    : quota - len(credited)
                ]
                promoted.extend(move)
                promoted_counts[ack_id] = len(move)
                tally(
                    ack_id, "aggregate_cap", -len(move)
                )
