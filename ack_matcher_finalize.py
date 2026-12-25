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
imports ack_matcher_sections, ack_matcher_count_cap, and
ack_matcher_deviation_cap only.
"""

from ack_matcher_sections import _slot_queue, _split_cap  # noqa: F401

# Track NE: the aggregate count-cap reassignment phase lives
# in ack_matcher_count_cap; re-exported here identically.
# Patch it in ack_matcher_count_cap.
from ack_matcher_count_cap import (  # noqa: E402,F401
    apply_aggregate_cap,
)

# Track RU: the aggregate deviation-cap phase lives in
# ack_matcher_deviation_cap; re-exported here identically.
# Patch it in ack_matcher_deviation_cap.
from ack_matcher_deviation_cap import (  # noqa: E402,F401
    apply_aggregate_deviation_cap,
)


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
    aggregate_cap = state.aggregate_cap
    aggregate_deviation_cap = state.aggregate_deviation_cap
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
        apply_aggregate_cap(
            state, tally, demoted, promoted,
            promoted_counts,
        )

    if aggregate_deviation_cap is not None:
        apply_aggregate_deviation_cap(
            state, tally, demoted, promoted,
            promoted_counts,
        )

    return demoted, promoted
