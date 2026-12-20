"""Ack matcher finalize pass (track MP).

Sectioned out of ack_matcher.py. This is a state-object
sectioning, not a pure move: the finalize pass was a closure
inside warning_acknowledgement_matcher, so it now takes the
per-delivery matcher state (the matches function plus the
tables built while streaming) as one explicit FinalizeState
object. The finalize body is the closure body verbatim, with
the closure names read off the state object, so behavior is
unchanged. ack_matcher re-exports both names identically;
patch them in this module, the canonical home. Leaf module:
imports ack_matcher_sections and the standard library only.
"""

from decimal import Decimal

from ack_matcher_sections import _slot_queue, _split_cap


class FinalizeState:
    """Per-delivery matcher state the finalize pass reads and
    updates: the matches function (its tally attributes are the
    counters) plus the credited and excess tables built while
    the delivery streamed through the matcher."""

    def __init__(
        self, matches, ack_info, credited_keys,
        aggregate_excess_keys, deviation_by_key, aggregate_cap,
        aggregate_deviation_cap, slot_queue_times=None,
    ):
        self.matches = matches
        self.ack_info = ack_info
        self.credited_keys = credited_keys
        self.aggregate_excess_keys = aggregate_excess_keys
        self.deviation_by_key = deviation_by_key
        self.aggregate_cap = aggregate_cap
        self.aggregate_deviation_cap = aggregate_deviation_cap
        self.slot_queue_times = slot_queue_times


def finalize_matcher(state):
    """Reassign aggregate-cap credit fairly, then enforce
    the aggregate deviation cap; return (demoted_keys,
    promoted_keys) for the engine counts. Idempotent: a
    second call moves nothing."""
    matches = state.matches
    ack_info = state.ack_info
    credited_keys = state.credited_keys
    aggregate_excess_keys = state.aggregate_excess_keys
    deviation_by_key = state.deviation_by_key
    aggregate_cap = state.aggregate_cap
    aggregate_deviation_cap = state.aggregate_deviation_cap
    slot_queue_times = state.slot_queue_times
    if matches._finalized:
        return [], []
    if aggregate_cap is None and (
        aggregate_deviation_cap is None
    ):
        return [], []
    matches._finalized = True
    demoted = []
    promoted = []
    promoted_counts = {}

    def tally(ack_id, reason, delta):
        entry = ack_info[ack_id]
        reasons = entry["excess_reasons"]
        reasons[reason] = reasons.get(reason, 0) + delta
        if not reasons[reason]:
            del reasons[reason]
        guards = entry["guard_reasons"]
        guards[reason] = guards.get(reason, 0) + delta
        if not guards[reason]:
            del guards[reason]
        matches.excess += delta
        if reason == "aggregate_cap":
            matches.aggregate_excess += delta
        elif reason == "aggregate_deviation_cap":
            matches.aggregate_deviation_excess += delta
        if entry.get("provisional"):
            matches.provisional_excess += delta
        matches.excess_by_ack[ack_id] = (
            matches.excess_by_ack.get(ack_id, 0) + delta
        )
        if not matches.excess_by_ack[ack_id]:
            del matches.excess_by_ack[ack_id]

    if aggregate_cap is not None:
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

    if aggregate_deviation_cap is not None:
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
        # headroom, so the next aggregate-excess warnings
        # take the freed credit instead of the cap going
        # unused. Priority rotates to the least recently
        # refill-credited rule identity: acknowledgements
        # sharing a column and rule kind share one queue
        # slot, so splitting one acknowledgement into
        # several cannot multiply its turns. A slot's
        # queue time is the latest credit-or-creation time
        # among its members, so a fresh split joins the
        # back of the queue instead of jumping ahead, and
        # crediting any member credits the slot (the
        # stamp lands on every member). Acknowledgement
        # id breaks ties, then validation order within
        # one acknowledgement. A candidate whose
        # deviation would break the deviation cap is
        # skipped and that guard is disclosed for it.
        if aggregate_cap is not None:
            credited_final = (
                matches.acknowledged_total
                - len(demoted) + len(promoted)
            )
            headroom = aggregate_cap - credited_final
            if headroom > 0:
                slot_times, slot_credited = (
                    _slot_queue(
                        ack_info, slot_queue_times
                    )
                )

                def refill_priority(ack_id):
                    info = ack_info[ack_id]
                    slot = (info["column"], info["rule"])
                    return (
                        slot_times.get(slot, ""),
                        # At equal queue time a slot that
                        # has never taken credit goes
                        # before one credited at that
                        # moment: the sleeper floor caps
                        # aging at the cycle start, it
                        # does not erase the wait.
                        1 if slot_credited.get(slot) else 0,
                        ack_id,
                    )

                for ack_id in sorted(
                    aggregate_excess_keys,
                    key=refill_priority,
                ):
                    if headroom <= 0:
                        break
                    excess_keys = aggregate_excess_keys[
                        ack_id
                    ]
                    start = promoted_counts.get(ack_id, 0)
                    for key in excess_keys[start:]:
                        if headroom <= 0:
                            break
                        amount = Decimal(0)
                        for owner, value in (
                            remaining_deviations.get(
                                key, []
                            )
                        ):
                            if owner == ack_id:
                                amount = value
                                break
                        if (
                            total + amount
                            > aggregate_deviation_cap
                        ):
                            guards = ack_info[ack_id][
                                "guard_reasons"
                            ]
                            guards[
                                "aggregate_deviation_cap"
                            ] = guards.get(
                                "aggregate_deviation_cap",
                                0,
                            ) + 1
                            continue
                        total += amount
                        promoted.append(key)
                        if ack_id not in (
                            matches.refill_credited
                        ):
                            matches.refill_credited.append(
                                ack_id
                            )
                        tally(
                            ack_id, "aggregate_cap", -1
                        )
                        headroom -= 1
    return demoted, promoted
