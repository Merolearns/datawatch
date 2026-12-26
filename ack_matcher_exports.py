"""Matcher bindings (track TT).

The track FL group of the acks facade lives here: the four
names acks binds from ack_matcher (the status helper, the
active check, the active-set reader, and the matcher
factory). acks re-exports every name here so existing
callers are unchanged, and store keeps resolving them
through acks; the identity chain leaf to canonical to acks
to store holds at every hop. Patch the bodies in their
canonical modules (ack_active for the status helper, the
active check, and the active-set reader, and
ack_matcher_factory for the matcher), reached through
ack_matcher; this module only binds the identical objects.
Leaf module: imports ack_matcher only. The full transitive
closure of ack_matcher (ack_active, ack_cadence, ack_core,
ack_deviation, ack_growth, ack_matcher_count_cap,
ack_matcher_credit, ack_matcher_deviation_cap,
ack_matcher_excess, ack_matcher_factory,
ack_matcher_finalize, ack_matcher_sections, dbconn, and
timeutil) never imports acks, so no cycle.
"""

import ack_matcher as _ack_matcher_module

_ack_status = _ack_matcher_module._ack_status
_ack_is_active = _ack_matcher_module._ack_is_active
active_warning_acknowledgements = (
    _ack_matcher_module.active_warning_acknowledgements
)
warning_acknowledgement_matcher = (
    _ack_matcher_module.warning_acknowledgement_matcher
)
