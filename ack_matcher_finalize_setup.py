"""Ack matcher finalize setup (track UO).

Sectioned out of ack_matcher_factory.py: building one
delivery matcher's finalize closure, the FinalizeState
construction plus the nested finalize wrapper. The
wrapper is verbatim: it resolves finalize_matcher
through the ack_matcher module object at call time
exactly as the nested original did, so patching
ack_matcher.finalize_matcher keeps intercepting
finalize. The state class and the ack_matcher module
object are passed in from the factory call site as
explicit arguments, so the factory code tree keeps
loading FinalizeState and _ack_matcher_module there
exactly as before. ack_matcher binds _make_finalize
identically, and the factory resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._make_finalize intercepts setup and
patching the leaf name does not. Leaf module: imports
nothing. The leaf function pickles under this module
path, which did not exist before; the setup it
replaces was inline in the factory and not picklable
by path, and no application module uses pickle at
runtime.
"""


def _make_finalize(
    matches, ack_info, credited_keys,
    aggregate_excess_keys, deviation_by_key,
    aggregate_cap, aggregate_deviation_cap,
    slot_queue_times, finalize_state_class,
    ack_matcher_module,
):
    """Build the finalize closure for one delivery's
    matcher: construct its FinalizeState from the
    streamed tables, and return the zero-argument
    finalize wrapper the factory hands to the attribute
    initialization."""
    state = finalize_state_class(
        matches, ack_info, credited_keys,
        aggregate_excess_keys, deviation_by_key,
        aggregate_cap, aggregate_deviation_cap,
        slot_queue_times,
    )

    def finalize():
        # Patch seam: this wrapper resolves
        # finalize_matcher through the ack_matcher
        # module object at call time, so patching
        # ack_matcher.finalize_matcher intercepts
        # finalize; patching the leaf name does not.
        return ack_matcher_module.finalize_matcher(state)

    return finalize
