"""Warning acknowledgement matcher factory (track QF).

Extracted verbatim from ack_matcher.py: the factory that builds
the engine matcher for one delivery's warnings. ack_matcher
re-exports warning_acknowledgement_matcher identically, so
existing callers are unchanged; patch the factory here, the
canonical home, except finalize_matcher: the nested finalize
wrapper still resolves it through the ack_matcher module object
at call time, so patching ack_matcher.finalize_matcher keeps
intercepting finalize exactly as before. Leaf module: imports
ack_core, ack_matcher_sections, ack_matcher_finalize, and the
standard library only; the ack_matcher import sits after the
function definition so both import orders work, and it is used
only for that one call-time lookup. Note this leaf is a cycle
participant, not import-isolated: importing it also loads
ack_matcher. The factory pickles under this module path, which
did not exist before; old-path pickles resolve through the
ack_matcher re-export, and no persisted function pickles are
known in the app.

Track RJ: the excess tally body lives in
ack_matcher_excess as _tally_excess; the nested _excess
helper below is a delegate that resolves it through the
ack_matcher module object at call time, the same seam
shape as finalize below, so patching
ack_matcher._tally_excess intercepts tallying and patching
the leaf name does not. The delegate passes the two
closure variables the tally used (the matcher and the
aggregate excess key map) as explicit arguments; the
tally statements themselves are unchanged in the leaf.

Track SC: the credit tail of the matches closure lives in
ack_matcher_credit as _record_match_credit; the closure
calls it through the ack_matcher module object at call
time, the same seam shape as the two delegates above, so
patching ack_matcher._record_match_credit intercepts
crediting and patching the leaf name does not. The tail's
closure variables (the matcher, the deviation and credited
key maps, both delivery caps, and the _excess delegate)
are passed as explicit arguments; the statements
themselves are unchanged in the leaf.

Track UE: the candidate admission gate of the matches
closure lives in ack_matcher_admission as _admit_entry;
the closure resolves it through the ack_matcher module
object at call time, the same seam shape as the delegates
above, so patching ack_matcher._admit_entry intercepts
admission and patching the leaf name does not. The gate
(the rule fingerprint check, the value check, and the
matched count) loads no module globals, so this code
tree's global set is unchanged by the move; in
particular the legacy backfill block below still loads
Decimal, abs, and _decimal_or_none here.

Track UG: the attribute initialization tail of the
factory lives in ack_matcher_attributes as
_init_matcher_attributes; the factory resolves it
through the ack_matcher module object at call time, the
same seam shape as the delegates above, so patching
ack_matcher._init_matcher_attributes intercepts
initialization and patching the leaf name does not. The
tail's one module global, _decimal_text, is passed from
the call site as an explicit argument, so this code
tree's global set is unchanged by the move; in
particular the legacy backfill block still loads
Decimal, abs, and _decimal_or_none here.

Track UI: the entry grouping at the head of the factory
lives in ack_matcher_grouping as _group_ack_entries; the
factory resolves it through the ack_matcher module
object at call time, the same seam shape as the
delegates above, so patching
ack_matcher._group_ack_entries intercepts grouping and
patching the leaf name does not. The grouping's one
module global, _ack_entry, is passed from the call site
as an explicit argument, so this code tree's global set
is unchanged by the move; in particular the legacy
backfill block still loads Decimal, abs, and
_decimal_or_none here.

Track UK: the ceiling and deviation guard decision of
the matches closure lives in ack_matcher_guards as
_guard_refusal; the closure resolves it through the
ack_matcher module object at call time, the same seam
shape as the delegates above, so patching
ack_matcher._guard_refusal intercepts the decision and
patching the leaf name does not. The decision's module
global, _deviation_fired, is passed from the call site
as an explicit argument, so this code tree's global set
is unchanged by the move; in particular the legacy
backfill block still loads Decimal, abs, and
_decimal_or_none here.

Track UM: the legacy backfill block of the matches
closure lives in ack_matcher_backfill as
_backfill_legacy_deviation; the closure resolves it
through the ack_matcher module object at call time, the
same seam shape as the delegates above, so patching
ack_matcher._backfill_legacy_deviation intercepts the
backfill and patching the leaf name does not. The
block's three module-level names, _decimal_or_none,
Decimal, and abs, are passed from the call site as
explicit arguments, so this code tree's global set is
unchanged by the move; the factory still loads Decimal,
abs, and _decimal_or_none here exactly as before.

Track UO: the finalize setup of the factory (the
FinalizeState construction plus the nested finalize
wrapper) lives in ack_matcher_finalize_setup as
_make_finalize; the factory resolves it through the
ack_matcher module object at call time, the same seam
shape as the delegates above, so patching
ack_matcher._make_finalize intercepts setup and
patching the leaf name does not. The wrapper still
resolves finalize_matcher through the ack_matcher
module object at call time; the module object and the
FinalizeState class are passed from the call site as
explicit arguments, so this code tree's global set is
unchanged by the move and the factory still loads
FinalizeState here exactly as before.

Track UQ: the excess tally delegate setup of the
factory (building the nested _excess helper the matches
closure hands to the guard decision and the credit
step) lives in ack_matcher_excess_setup as
_make_excess; the factory resolves it through the
ack_matcher module object at call time, the same seam
shape as the delegates above, so patching
ack_matcher._make_excess intercepts delegate setup and
patching the leaf name does not. The delegate is built
after the matches closure exists so it can close over
the matcher itself, and it still resolves the tally
through the ack_matcher module object at call time, so
patching ack_matcher._tally_excess keeps intercepting
tallying exactly as before. The matcher, the aggregate
excess key map, and the module object are passed from
the call site as explicit arguments, so this code
tree's global set is unchanged by the move.
"""

from decimal import Decimal

from ack_core import _decimal_or_none, _decimal_text
from ack_matcher_finalize import FinalizeState
from ack_matcher_sections import _ack_entry, _deviation_fired


def warning_acknowledgement_matcher(
    acknowledgements, aggregate_cap=None,
    aggregate_deviation_cap=None, slot_queue_times=None,
):
    """Engine matcher (column, rule, value, group, group_by) ->
    bool. A value-specific acknowledgement matches only that exact
    value; a value-free one matches every value for the column and
    rule. A per-group acknowledgement matches that named group's
    warnings under the grouped rule however they are attributed,
    and no other group's.

    Growth guard: each acknowledgement covers up to its ceiling of
    matching warnings in one delivery, in the order validation
    reports them. Matches past the ceiling return False, so they
    count as ordinary unacknowledged warnings for that run, and
    are tallied on matcher.excess for disclosure. A NULL ceiling
    (acknowledgements made before the guard) is unlimited. One
    matcher serves one validation; counts never carry across runs.

    Two more guards share the excess tally, each tallied apart so
    disclosure can name the guard that fired. Deviation bound: a
    numeric aggregate acknowledgement covers only deviations up
    to its bound; a larger deviation, or a failure with no
    numeric deviation under a bounded acknowledgement, counts
    again. Aggregate cap: total acknowledged warnings in the
    delivery stop at the dataset cap, so many per-group
    ceilings cannot multiply into unbounded cover. Streaming
    credits in validation order, then finalize() reassigns cap
    credit fairly: each acknowledgement's reviewed volume is
    reserved first and shared headroom is split in proportion
    to growth past reviewed volume, so excess is attributed to
    the acknowledgements that grew, independent of row or rule
    order. Each excess warning carries exactly one reason:
    ceiling, then deviation, then aggregate cap, then the
    aggregate deviation cap, in that precedence.
    Per-acknowledgement reasons land on
    ack_info[id]["excess_reasons"]. The aggregate deviation
    cap bounds total acknowledged absolute deviation across
    numeric aggregate acknowledgements; finalize() demotes
    the largest credited deviations first, so attribution does
    not depend on validation order. Excess from an
    acknowledgement whose backfilled guards are still
    provisional is tallied apart, so alert and run wording can
    say the limits are provisional.

    A whole-rule group-sum acknowledgement with per-group
    bounds judges each group against its own bound; a group
    never observed when the acknowledgement was made gets the
    floor bound only. An owner-set materiality percentage of
    the expected total widens the bound when it is larger.
    Legacy acknowledgements (no ceiling, or a numeric rule
    with no deviation bound) match unlimited on this delivery
    and record what they matched on ack_info, so the caller
    can backfill the standard guards for the next delivery.
    """
    # Patch seam: the entry grouping resolves through the
    # ack_matcher module object at call time, so patching
    # ack_matcher._group_ack_entries intercepts grouping;
    # patching the leaf name in ack_matcher_grouping does
    # not. The entry builder is passed explicitly so this
    # code tree keeps loading _ack_entry here exactly as
    # before.
    groups, group_entries, ack_info = (
        _ack_matcher_module._group_ack_entries(
            acknowledgements, _ack_entry
        )
    )

    credited_keys = {}
    aggregate_excess_keys = {}
    # Absolute deviation per candidate key, for the aggregate
    # deviation cap finalize pass.
    deviation_by_key = {}

    def matches(
        column, rule, value, group=None, group_by=None,
        rule_fingerprint=None, deviation=None, row=None,
        expected=None,
    ):
        candidates = list(groups.get((column, rule), ()))
        if group is not None:
            candidates += group_entries.get((group_by, rule, group), ())
        for entry in candidates:
            # Patch seam: the admission gate resolves
            # through the ack_matcher module object at
            # call time, so patching
            # ack_matcher._admit_entry intercepts
            # admission; patching the leaf name in
            # ack_matcher_admission does not.
            if not _ack_matcher_module._admit_entry(
                entry, rule_fingerprint, value
            ):
                continue
            # Patch seam: the legacy backfill resolves
            # through the ack_matcher module object at
            # call time, so patching
            # ack_matcher._backfill_legacy_deviation
            # intercepts the backfill; patching the leaf
            # name in ack_matcher_backfill does not. The
            # decimal parser, the Decimal class, and the
            # abs builtin are passed explicitly so this
            # code tree keeps loading _decimal_or_none,
            # Decimal, and abs here exactly as before.
            _ack_matcher_module._backfill_legacy_deviation(
                entry, group, deviation, _decimal_or_none,
                Decimal, abs,
            )
            # Patch seam: the guard decision resolves
            # through the ack_matcher module object at
            # call time, so patching
            # ack_matcher._guard_refusal intercepts the
            # decision; patching the leaf name in
            # ack_matcher_guards does not. The deviation
            # guard is passed explicitly so this code
            # tree keeps loading _deviation_fired here
            # exactly as before.
            guard_fired, refusal, aggregate_full = (
                _ack_matcher_module._guard_refusal(
                    entry, group, deviation, expected,
                    aggregate_cap, matches, _excess,
                    _deviation_fired,
                )
            )
            if guard_fired:
                return refusal
            key = (column, rule, group, group_by, row)
            # Patch seam: the credit step resolves through
            # the ack_matcher module object at call time, so
            # patching ack_matcher._record_match_credit
            # intercepts crediting; patching the leaf name
            # in ack_matcher_credit does not.
            return _ack_matcher_module._record_match_credit(
                matches, entry, key, deviation, aggregate_full,
                aggregate_cap, aggregate_deviation_cap,
                deviation_by_key, credited_keys, _excess,
            )
        return False

    # Patch seam: the excess delegate setup resolves
    # through the ack_matcher module object at call
    # time, so patching ack_matcher._make_excess
    # intercepts delegate setup; patching the leaf name
    # in ack_matcher_excess_setup does not. The delegate
    # is built here, after matches exists, so it can
    # close over the matcher itself; it still resolves
    # the tally through the ack_matcher module object
    # at call time, so patching
    # ack_matcher._tally_excess keeps intercepting
    # tallying exactly as before.
    _excess = _ack_matcher_module._make_excess(
        matches, aggregate_excess_keys,
        _ack_matcher_module,
    )

    # Patch seam: the finalize setup resolves through the
    # ack_matcher module object at call time, so patching
    # ack_matcher._make_finalize intercepts setup;
    # patching the leaf name in
    # ack_matcher_finalize_setup does not. The state
    # class and the module object itself are passed
    # explicitly so this code tree keeps loading
    # FinalizeState and _ack_matcher_module here exactly
    # as before.
    finalize = _ack_matcher_module._make_finalize(
        matches, ack_info, credited_keys,
        aggregate_excess_keys, deviation_by_key,
        aggregate_cap, aggregate_deviation_cap,
        slot_queue_times, FinalizeState,
        _ack_matcher_module,
    )

    # Patch seam: the attribute initialization resolves
    # through the ack_matcher module object at call time,
    # so patching ack_matcher._init_matcher_attributes
    # intercepts initialization; patching the leaf name in
    # ack_matcher_attributes does not. The decimal text
    # helper is passed explicitly so this code tree keeps
    # loading _decimal_text here exactly as before.
    return _ack_matcher_module._init_matcher_attributes(
        matches, finalize, ack_info, aggregate_cap,
        aggregate_deviation_cap, _decimal_text,
    )

# Load-bearing: this import must stay after the function
# definition above. ack_matcher imports this leaf at module
# scope to re-export the factory, so importing ack_matcher here
# at the top would be circular; at this point both modules are
# fully defined enough for the call-time lookup in finalize().
import ack_matcher as _ack_matcher_module  # noqa: E402
