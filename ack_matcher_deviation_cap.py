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
home. Leaf module: imports ack_matcher_sections and the
standard library only; it never imports
ack_matcher_finalize or ack_matcher.
"""

from decimal import Decimal

from ack_matcher_sections import _slot_queue


def apply_aggregate_deviation_cap(
    state, tally, demoted, promoted, promoted_counts,
):
    """Enforce the aggregate deviation cap over the
    credited warnings, then refill freed count-cap
    headroom. Mutates demoted and promoted in place."""
    matches = state.matches
    ack_info = state.ack_info
    credited_keys = state.credited_keys
    aggregate_excess_keys = state.aggregate_excess_keys
    deviation_by_key = state.deviation_by_key
    aggregate_cap = state.aggregate_cap
    aggregate_deviation_cap = state.aggregate_deviation_cap
    slot_queue_times = state.slot_queue_times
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
