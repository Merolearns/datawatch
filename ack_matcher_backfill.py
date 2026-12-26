"""Warning acknowledgement matcher legacy backfill
(track UM).

Extracted verbatim from the matches closure in
ack_matcher_factory.py: when an admitted candidate is a
legacy acknowledgement (one made before the standard
guards existed, so it has no ceiling, no reviewed count,
or no deviation bound), this step records the largest
absolute deviation the acknowledgement has matched on
this delivery, per group, on the entry's
backfill_deviations map, so the caller can backfill the
standard guards for the next delivery. A delivery with
no numeric deviation records zero for the group; a later
deviation replaces the stored one only when it is larger
in absolute value. Non-legacy candidates are untouched.
The closure variables the block used (the candidate
entry, the warning's group, and its deviation) plus the
three names it loaded from the factory module (the
decimal parser, the Decimal class, and the abs builtin)
are explicit parameters here; the statement body is
otherwise unchanged, and passing those names from the
factory call site keeps the factory code tree's global
set unchanged by the move.

ack_matcher binds _backfill_legacy_deviation
identically, and the factory's matches closure resolves
it through the ack_matcher module object at call time,
the same seam shape as the finalize, excess tally,
credit, admission, grouping, attribute initialization,
and guard delegates. Patch
ack_matcher._backfill_legacy_deviation to intercept the
backfill for factory matchers; patching
_backfill_legacy_deviation here does not reach the
factory. Leaf module: imports nothing, so it is
import-isolated in a fresh interpreter. The function is
new (the block was previously inline and not picklable
by path); it pickles under this module path, and no
application module uses pickle at runtime.
"""


def _backfill_legacy_deviation(
    entry, group, deviation, _decimal_or_none, Decimal,
    abs,
):
    if entry["legacy"]:
        delivered_now = _decimal_or_none(deviation)
        key_group = group
        current = entry["backfill_deviations"].get(
            key_group
        )
        if current is None or (
            delivered_now is not None
            and (
                current is None
                or abs(delivered_now) > abs(current)
            )
        ):
            entry["backfill_deviations"][key_group] = (
                delivered_now
                if delivered_now is not None
                else Decimal(0)
            )
