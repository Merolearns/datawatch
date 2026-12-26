"""Ack matcher deviation-cap refill pass (track TU).

Sectioned out of ack_matcher_deviation_cap.py: the
refill phase of the aggregate deviation-cap pass,
moved verbatim. After deviation demotion frees
count-cap headroom, the next aggregate-excess
warnings take the freed credit in slot-queue order,
skipping any candidate whose deviation would break
the deviation cap and disclosing that guard for it.
It reads the matcher state off the FinalizeState
object and promotes keys through the finalize tally
callback, exactly as the enclosing pass does, so the
FinalizeState tally-attribute protocol and behavior
are unchanged. ack_matcher_deviation_cap re-exports
the name identically; patch it in this module, the
canonical home. Leaf module: imports
ack_matcher_sections and the standard library only;
it never imports ack_matcher_deviation_cap,
ack_matcher_finalize, or ack_matcher.

Contracts the extraction relies on, each pinned in
the track TU pin file: the function returns None
(the block it came from was the tail of the
enclosing pass and performed no return of its own);
the only parameter it ever rebinds is its local
running total, which the resident never reads after
the call (the call is the resident's last
statement); promoted is mutated in place by append
only, demoted, promoted_counts, and
remaining_deviations are read only, and the tally
callback is only called. The four state fields the
leaf reads (matches, aggregate_excess_keys,
aggregate_cap, slot_queue_times) are read at refill
time; the demotion phase never assigns a state
attribute (pinned by an AST scan and by field
identity through a demoting pass), and the state is
a plain attribute bag, so the refill-time values
are the entry-time values. The function is new: the
block it came from was inline and unpicklable, and
apply_aggregate_deviation_cap keeps its original
module path, so no pickle path changed; no
persisted function pickles are known in the app.
"""

from decimal import Decimal

from ack_matcher_sections import _slot_queue


def refill_deviation_headroom(
    state, tally, demoted, promoted, promoted_counts,
    total, remaining_deviations,
):
    """Refill count-cap headroom freed by deviation
    demotion from the aggregate-excess warnings.
    Mutates promoted in place; no-op when the state
    carries no aggregate cap."""
    matches = state.matches
    ack_info = state.ack_info
    aggregate_excess_keys = state.aggregate_excess_keys
    aggregate_cap = state.aggregate_cap
    aggregate_deviation_cap = state.aggregate_deviation_cap
    slot_queue_times = state.slot_queue_times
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
