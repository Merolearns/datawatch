"""Warning acknowledgement excess tally (track RJ).

Extracted verbatim from the nested _excess helper inside
warning_acknowledgement_matcher in ack_matcher_factory.py:
the tally applied when a warning passes an acknowledgement's
limits. Each excess warning carries exactly one reason, in
the precedence the factory applies before calling here
(ceiling, then deviation, then aggregate cap, then the
aggregate deviation cap); every guard that demonstrably
fired is also recorded on the entry's guard_reasons, so
simultaneous violations are not hidden behind the winner,
and excess from a provisional acknowledgement is tallied
apart so alert and run wording can say the limits are
provisional. The two closure variables the nested helper
used, the matcher itself and the aggregate excess key map,
are explicit parameters here; the statement body is
otherwise unchanged.

ack_matcher binds _tally_excess identically, and the
factory's nested _excess delegate resolves it through the
ack_matcher module object at call time. Patch
ack_matcher._tally_excess to intercept tallying for factory
matchers; patching _tally_excess here does not reach the
factory, the same asymmetry as the factory's
finalize_matcher seam. Leaf module: imports nothing, so it
is import-isolated in a fresh interpreter. The function
pickles under this module path, which did not exist before;
the nested helper it replaces was not picklable by path,
and no persisted function pickles are known in the app.
"""


def _tally_excess(
    matches, aggregate_excess_keys, entry, reason,
    key=None, also=(),
):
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
