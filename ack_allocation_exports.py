"""Allocation and refill bindings (track TS).

The track FJ group of the acks facade lives here: the six
names acks binds from ack_allocation (the aggregate cap
setter, the refill slot times reader, the refill queue, the
orphan slot expiry, the matched-count recorder, and the
aggregate deviation cap setter). acks re-exports every name
here so existing callers are unchanged, and store keeps
resolving them through acks; the identity chain leaf to
canonical to acks to store holds at every hop. The two cap
setters live in ack_allocation; the refill names live in
ack_refill and the matched-count recorder lives in
ack_matched_counts, and all four reach this leaf through
ack_allocation, exactly as they reached acks before. Patch
the bodies in ack_allocation, ack_refill, and
ack_matched_counts, the canonical modules; this module
only binds the identical objects. Leaf module: imports
ack_allocation only; ack_allocation does not import acks,
so no cycle.
"""

import ack_allocation as _ack_allocation_module

set_ack_aggregate_cap = _ack_allocation_module.set_ack_aggregate_cap
ack_refill_slot_times = _ack_allocation_module.ack_refill_slot_times
ack_refill_queue = _ack_allocation_module.ack_refill_queue
expire_orphan_refill_slots = (
    _ack_allocation_module.expire_orphan_refill_slots
)
record_ack_matched_counts = (
    _ack_allocation_module.record_ack_matched_counts
)
set_ack_aggregate_deviation_cap = (
    _ack_allocation_module.set_ack_aggregate_deviation_cap
)
