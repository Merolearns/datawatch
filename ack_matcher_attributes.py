"""Warning acknowledgement matcher attribute initialization
(track UG).

Extracted verbatim from the tail of
warning_acknowledgement_matcher in ack_matcher_factory.py:
once the factory has built the matches closure and its
finalize wrapper, this step attaches the finalize wrapper
and the starting delivery state every caller reads (the
refill list, the finalized flag, the excess tallies, both
delivery caps with the aggregate deviation cap stored as
decimal text, the acknowledged total, and the
acknowledgement info map) and returns the matcher. The
closure variables the tail used (the matcher, the finalize
wrapper, the info map, and both caps) plus the decimal
text helper are explicit parameters here; the statement
body is otherwise unchanged, and passing the helper from
the factory call site keeps the factory code tree's
global set unchanged by the move.

ack_matcher binds _init_matcher_attributes identically,
and the factory resolves it through the ack_matcher
module object at call time, the same seam shape as the
finalize, excess tally, credit, and admission delegates.
Patch ack_matcher._init_matcher_attributes to intercept
initialization for factory matchers; patching
_init_matcher_attributes here does not reach the factory.
Leaf module: imports nothing, so it is import-isolated in
a fresh interpreter. The function pickles under this
module path, which did not exist before; the attribute
tail it replaces was inline in the factory and not
picklable by path, and no persisted function pickles are
known in the app.
"""


def _init_matcher_attributes(
    matches, finalize, ack_info, aggregate_cap,
    aggregate_deviation_cap, _decimal_text,
):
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
