"""Ack matcher excess delegate setup (track UQ).

Sectioned out of ack_matcher_factory.py: building one
delivery matcher's excess tally delegate, the nested
_excess helper the matches closure hands to the guard
decision and the credit step whenever a guard refuses a
warning. The delegate is verbatim: it resolves
_tally_excess through the ack_matcher module object at
call time exactly as the nested original did, so
patching ack_matcher._tally_excess keeps intercepting
tallying. The matcher and the aggregate excess key map
are passed in from the factory as explicit arguments;
the delegate is built after the matches closure exists
so it can close over the matcher itself, exactly as the
nested original closed over it. ack_matcher binds
_make_excess identically, and the factory resolves it
through the ack_matcher module object at call time, so
patching ack_matcher._make_excess intercepts delegate
setup and patching the leaf name does not. Leaf module:
imports nothing. The leaf function pickles under this
module path, which did not exist before; the delegate
it replaces was a nested closure in the factory and not
picklable by path, and no application module uses
pickle at runtime.
"""


def _make_excess(matches, aggregate_excess_keys, ack_matcher_module):
    """Build the excess tally delegate for one delivery's
    matcher: the delegate the matches closure passes to
    the guard decision and the credit step, which tallies
    each refused warning under the guard that fired."""

    def _excess(entry, reason, key=None, also=()):
        # Patch seam: this delegate resolves the tally
        # through the ack_matcher module object at call
        # time, so patching ack_matcher._tally_excess
        # intercepts tallying; patching the leaf name in
        # ack_matcher_excess does not.
        return ack_matcher_module._tally_excess(
            matches, aggregate_excess_keys, entry, reason,
            key, also,
        )

    return _excess
