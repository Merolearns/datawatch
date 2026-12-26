"""Ceiling, deviation, claim, and renewal bindings (track TN).

The track FR group of the acks facade lives here: the five
names acks binds from ack_ceiling (the ceiling raise and the
deviation-bound raise defined there, the next-delivery
claim/consume pair it re-exports from ack_next_delivery, and
the 30-day renewal it re-exports from ack_renewal). acks
re-exports every name here so existing callers are unchanged,
and store keeps resolving them through acks; the identity
chain leaf to acks to store holds at every hop. Patch the
bodies in their canonical modules (ack_ceiling,
ack_next_delivery, ack_renewal); this module only binds the
identical objects. Leaf module: imports ack_ceiling only.
"""

import ack_ceiling as _ack_ceiling_module

raise_acknowledgement_ceiling = (
    _ack_ceiling_module.raise_acknowledgement_ceiling
)
raise_acknowledgement_deviation_bound = (
    _ack_ceiling_module.raise_acknowledgement_deviation_bound
)
claim_next_delivery_acknowledgements = (
    _ack_ceiling_module.claim_next_delivery_acknowledgements
)
consume_next_delivery_acknowledgements = (
    _ack_ceiling_module.consume_next_delivery_acknowledgements
)
renew_acknowledgement = _ack_ceiling_module.renew_acknowledgement
