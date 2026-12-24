"""Acknowledgement growth guard constants and helpers (track RA).

Extracted verbatim from ack_core.py; ack_core re-exports every
name here so existing callers are unchanged, and the identity
chain leaf, ack_core, acks, store holds for every name. Leaf
module: imports the standard library only. Patch constants and
helpers here, not on ack_core or acks, when a test needs to
change behavior: the functions below read this module's own
globals, so rebinding a name on ack_core does not reach them.
"""

# Growth guard: an acknowledgement covers the volume it was made
# for, not unbounded growth. The ceiling is the greater of twice
# the observed count or the observed count plus ten; warnings past
# the ceiling in one delivery count as unacknowledged for that run.
ACK_GROWTH_MULTIPLIER = 2
ACK_GROWTH_HEADROOM = 10
MAX_ACK_CEILING = 1_000_000
# Near-ceiling indicator: flag an acknowledgement when the latest
# delivery matched at least this share of its ceiling, so the
# owner can raise it before growth starts counting again.
ACK_NEAR_CEILING_SHARE = 0.8
# Aggregate cap: per-group ceilings multiply, so total
# acknowledged warnings in one delivery are also capped per
# dataset. The owner can set the cap; unset, it derives from the
# active acknowledgements: the total volume the owner reviewed
# across active
# acknowledgements plus growth headroom (ten, or a quarter of
# the reviewed volume when that is larger, so a large book is
# not held to a flat ten). One acknowledgement
# therefore keeps its own ceiling, while many acknowledgements
# together cover about the reviewed volume, not the sum of every
# ceiling. Acknowledgements made before the growth guard carry
# no ceiling or observed volume; a dataset with only those has
# no derived cap until the owner sets one.
MAX_ACK_AGGREGATE_CAP = 100_000_000


def ack_near_ceiling(ack):
    ceiling = ack.get("ceiling")
    matched = ack.get("last_matched_count")
    return bool(
        ceiling
        and matched is not None
        and matched >= ACK_NEAR_CEILING_SHARE * ceiling
    )


def ack_ceiling_for(observed_count):
    return max(
        ACK_GROWTH_MULTIPLIER * observed_count,
        observed_count + ACK_GROWTH_HEADROOM,
    )


def ack_aggregate_cap_for(owner_cap, acknowledgements):
    """Effective dataset aggregate cap for one delivery.

    An owner-set cap wins and bounds every acknowledgement,
    legacy ones included. Unset, the cap derives from the
    acknowledgements in force (see MAX_ACK_AGGREGATE_CAP note):
    total observed volume plus headroom (ten, or a quarter of
    the reviewed volume), so one large ceiling cannot fund
    growth in other acknowledgements. A single acknowledgement
    keeps its own ceiling. None means no aggregate cap
    applies, which happens when no acknowledgement is in force
    or any in force predates the growth guard: a derived cap
    never silently bounds a legacy acknowledgement that was
    promised unlimited, so bounding a mixed set is the owner's
    explicit cap.
    """
    if owner_cap is not None:
        return owner_cap
    if not acknowledgements:
        return None
    if any(
        ack.get("ceiling") is None
        or ack.get("observed_count") is None
        for ack in acknowledgements
    ):
        return None
    reviewed = sum(
        ack["observed_count"] for ack in acknowledgements
    )
    headroom = max(ACK_GROWTH_HEADROOM, reviewed // 4)
    derived = reviewed + headroom
    if len(acknowledgements) == 1:
        derived = max(derived, acknowledgements[0]["ceiling"])
    return derived
