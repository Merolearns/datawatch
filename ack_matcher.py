"""Warning acknowledgement matcher (track FL acks split).

Extracted verbatim from acks.py: which acknowledgements are in
force for a run, and the matcher that applies them to a delivery's
warnings. acks re-exports every name here so existing callers are
unchanged; patch them in this module, the canonical home. Leaf
module: imports ack_active, ack_core,
ack_matcher_count_cap, ack_matcher_finalize,
ack_matcher_sections, and the standard library only.
"""

# Retained namespace: Decimal stays importable through
# ack_matcher, as it was before track QF, even though the
# factory body that used it moved to ack_matcher_factory.
from decimal import Decimal  # noqa: F401

import ack_core as _ack_core_module
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)

# Track HO: status and active-set helpers live in ack_active;
# re-exported here identically. Patch them in ack_active.
from ack_matcher_sections import (  # noqa: E402,F401
    _ack_entry,
    _deviation_fired,
    _slot_queue,
    _split_cap,
)
from ack_active import (  # noqa: E402,F401
    _ack_is_active,
    _ack_status,
    active_warning_acknowledgements,
)

# Track MP: the finalize pass lives in
# ack_matcher_finalize; re-exported here identically.
# Patch it in ack_matcher_finalize.
from ack_matcher_finalize import (  # noqa: E402,F401
    FinalizeState,
    finalize_matcher,
)

# Track NE: the finalize count-cap phase lives in
# ack_matcher_count_cap; re-exported here identically.
# Patch it in ack_matcher_count_cap.
from ack_matcher_count_cap import (  # noqa: E402,F401
    apply_aggregate_cap,
)


# Track RJ: the excess tally lives in ack_matcher_excess;
# bound here identically. The factory's nested delegate
# resolves it through this module at call time, so patch
# _tally_excess here to intercept tallying for factory
# matchers, or in ack_matcher_excess for direct leaf
# callers.
from ack_matcher_excess import _tally_excess  # noqa: E402,F401


# Track SC: the matcher credit step lives in
# ack_matcher_credit; bound here identically. The factory's
# matches closure resolves it through this module at call
# time, so patch _record_match_credit here to intercept
# crediting for factory matchers, or in ack_matcher_credit
# for direct leaf callers.
from ack_matcher_credit import _record_match_credit  # noqa: E402,F401


# Track UE: the candidate admission gate lives in
# ack_matcher_admission; bound here identically. The
# factory's matches closure resolves it through this
# module at call time, so patch _admit_entry here to
# intercept admission for factory matchers, or in
# ack_matcher_admission for direct leaf callers.
from ack_matcher_admission import _admit_entry  # noqa: E402,F401


# Track UG: the matcher attribute initialization lives in
# ack_matcher_attributes; bound here identically. The
# factory resolves it through this module at call time, so
# patch _init_matcher_attributes here to intercept
# initialization for factory matchers, or in
# ack_matcher_attributes for direct leaf callers.
from ack_matcher_attributes import _init_matcher_attributes  # noqa: E402,F401


# Track UI: the matcher entry grouping lives in
# ack_matcher_grouping; bound here identically. The
# factory resolves it through this module at call time,
# so patch _group_ack_entries here to intercept grouping
# for factory matchers, or in ack_matcher_grouping for
# direct leaf callers.
from ack_matcher_grouping import _group_ack_entries  # noqa: E402,F401


# Track UK: the matcher guard refusal lives in
# ack_matcher_guards; bound here identically. The
# factory's matches closure resolves it through this
# module at call time, so patch _guard_refusal here to
# intercept the guard decision for factory matchers, or
# in ack_matcher_guards for direct leaf callers.
from ack_matcher_guards import _guard_refusal  # noqa: E402,F401


# Track UM: the matcher legacy backfill lives in
# ack_matcher_backfill; bound here identically. The
# factory's matches closure resolves it through this
# module at call time, so patch
# _backfill_legacy_deviation here to intercept the
# backfill for factory matchers, or in
# ack_matcher_backfill for direct leaf callers.
from ack_matcher_backfill import (  # noqa: E402,F401
    _backfill_legacy_deviation,
)


# Track UO: the matcher finalize setup lives in
# ack_matcher_finalize_setup; bound here identically.
# The factory resolves it through this module at call
# time, so patch _make_finalize here to intercept setup
# for factory matchers, or in
# ack_matcher_finalize_setup for direct leaf callers.
from ack_matcher_finalize_setup import _make_finalize  # noqa: E402,F401


# Track UQ: the matcher excess delegate setup lives in
# ack_matcher_excess_setup; bound here identically. The
# factory resolves it through this module at call time,
# so patch _make_excess here to intercept delegate setup
# for factory matchers, or in ack_matcher_excess_setup
# for direct leaf callers. The delegate it builds still
# resolves _tally_excess through this module at call
# time, exactly as the nested original did.
from ack_matcher_excess_setup import _make_excess  # noqa: E402,F401


# Track QF: the matcher factory lives in
# ack_matcher_factory; re-exported here identically.
# Patch it in ack_matcher_factory, except finalize_matcher,
# which the factory still resolves through this module.
from ack_matcher_factory import (  # noqa: E402,F401
    warning_acknowledgement_matcher,
)
