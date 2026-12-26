"""Ack matcher guard refusal (track UK).

Extracted verbatim from ack_matcher_factory: the ceiling
and deviation guard decision inside the matches closure.
Given one admitted candidate, it reports whether a guard
refuses the match, the excess tally result to return in
that case, and whether the aggregate cap is already full,
which the credit step that follows the decision still
needs. ack_matcher binds _guard_refusal identically, and
the factory's matches closure resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._guard_refusal intercepts the guard decision
for factory matchers and patching the name here does not.
The decision's module global, the deviation guard, and
the closure's excess delegate are passed in as explicit
arguments, so the factory code tree keeps loading the
deviation guard exactly as before. Leaf module: imports
nothing. The function is new (the block was previously
inline and not picklable by path); it pickles under this
module path, and no application module uses pickle at
runtime.
"""


def _guard_refusal(
    entry, group, deviation, expected, aggregate_cap,
    matches, excess, deviation_fired,
):
    """Guard decision for one admitted candidate.

    Returns (fired, refusal, aggregate_full): fired says
    whether a guard refused the match, refusal is the
    excess delegate's result to return in that case, and
    aggregate_full reports the aggregate cap state either
    way, for the credit step.
    """
    ceiling = entry["ceiling"]
    ceiling_fired = (
        ceiling is not None
        and entry["matched"] > ceiling
    )
    deviation_hit = deviation_fired(
        entry, group, deviation, expected
    )
    aggregate_full = (
        aggregate_cap is not None
        and matches.acknowledged_total >= aggregate_cap
    )
    if ceiling_fired or deviation_hit:
        also = []
        if ceiling_fired and deviation_hit:
            also.append("deviation")
        if aggregate_full:
            also.append("aggregate_cap")
        return True, excess(
            entry,
            "ceiling" if ceiling_fired else "deviation",
            also=also,
        ), aggregate_full
    return False, None, aggregate_full
