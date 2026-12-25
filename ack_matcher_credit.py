"""Warning acknowledgement matcher credit step (track SC).

Extracted verbatim from the credit tail of the nested
matches closure inside warning_acknowledgement_matcher in
ack_matcher_factory.py: once a candidate acknowledgement
has passed the ceiling and deviation guards, this step
records the warning's absolute deviation for the aggregate
deviation cap, tallies an aggregate-cap excess when the
delivery cap is already full, and otherwise counts the
warning as acknowledged and remembers its key so the
finalize pass can reassign cap credit fairly. The closure
variables the tail used (the matcher itself, the deviation
and credited key maps, both delivery caps, and the nested
excess delegate) are explicit parameters here; the
statement body is otherwise unchanged.

ack_matcher binds _record_match_credit identically, and
the factory's matches closure resolves it through the
ack_matcher module object at call time, the same seam
shape as the finalize and excess tally delegates. Patch
ack_matcher._record_match_credit to intercept crediting
for factory matchers; patching _record_match_credit here
does not reach the factory. Leaf module: imports ack_core
only, so it is import-isolated in a fresh interpreter. The
function pickles under this module path, which did not
exist before; the closure tail it replaces was not
picklable by path, and no persisted function pickles are
known in the app.
"""

from ack_core import _decimal_or_none


def _record_match_credit(
    matches, entry, key, deviation, aggregate_full,
    aggregate_cap, aggregate_deviation_cap,
    deviation_by_key, credited_keys, excess,
):
    delivered_abs = _decimal_or_none(deviation)
    if delivered_abs is not None:
        deviation_by_key.setdefault(key, []).append(
            (entry["id"], abs(delivered_abs))
        )
    if aggregate_full:
        return excess(entry, "aggregate_cap", key)
    matches.acknowledged_total += 1
    if (
        aggregate_cap is not None
        or aggregate_deviation_cap is not None
    ):
        credited_keys.setdefault(entry["id"], []).append(
            key
        )
    return True
