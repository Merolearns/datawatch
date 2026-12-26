"""Ack matcher candidate admission (track UE).

Extracted verbatim from the matches closure in
ack_matcher_factory.py: the admission gate each candidate
acknowledgement passes before it can cover a warning. A
candidate whose rule fingerprint is set and differs from
the warning's fingerprint is skipped; a value-specific
candidate whose value differs from the warning's value is
skipped. An admitted candidate counts the attempt on its
matched tally, in validation order, before any guard is
judged, exactly as the inline steps did. The factory's
matches closure resolves this step through the ack_matcher
module object at call time, the same seam shape as the
excess tally and credit delegates, so patching
ack_matcher._admit_entry intercepts admission for factory
matchers and patching the leaf name here does not. The
step loads no module globals, so the factory code tree's
pinned global set is unchanged by the move. Leaf module:
imports nothing beyond the standard library; it is not a
cycle participant.
"""


def _admit_entry(entry, rule_fingerprint, value):
    if (
        entry["rule_fingerprint"] is not None
        and entry["rule_fingerprint"] != rule_fingerprint
    ):
        return False
    if entry["value"] is not None and entry["value"] != value:
        return False
    entry["matched"] += 1
    return True
