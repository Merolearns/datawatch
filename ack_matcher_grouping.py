"""Warning acknowledgement matcher entry grouping
(track UI).

Extracted verbatim from the head of
warning_acknowledgement_matcher in ack_matcher_factory.py:
before the factory's matcher can judge a delivery, the
acknowledgements are sorted into the lookup shapes the
matches closure reads (the plain entries keyed by column
and rule, the per-group entries keyed by grouping column,
rule, and group, and the acknowledgement info map keyed by
acknowledgement id that every later pass reads). The
entry builder the block used is an explicit parameter
here; the statement body is otherwise unchanged, and
passing the builder from the factory call site keeps the
factory code tree's global set unchanged by the move.

ack_matcher binds _group_ack_entries identically, and the
factory resolves it through the ack_matcher module object
at call time, the same seam shape as the finalize, excess
tally, credit, admission, and attribute initialization
delegates. Patch ack_matcher._group_ack_entries to
intercept grouping for factory matchers; patching
_group_ack_entries here does not reach the factory. Leaf
module: imports nothing, so it is import-isolated in a
fresh interpreter. The function pickles under this module
path, which did not exist before; the grouping block it
replaces was inline in the factory and not picklable by
path, and no persisted function pickles are known in the
app.
"""


def _group_ack_entries(acknowledgements, _ack_entry):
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
    return groups, group_entries, ack_info
