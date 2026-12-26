"""Alert candidates, guard notice, and materiality bindings (track TQ).

The track FT group of the acks facade lives here: the six
names acks binds from ack_alerts (the alert marker columns,
the alert candidates reader, the alerted marker, the guard
notice pair, and the materiality setter). acks re-exports
every name here so existing callers are unchanged, and store
keeps resolving them through acks; the identity chain leaf
to canonical to acks to store holds at every hop, including
the shared _ACK_ALERT_MARKERS dict. Patch the bodies in
ack_alerts, the canonical module; this module only binds
the identical objects. Leaf module: imports ack_alerts
only; ack_alerts does not import acks, so no cycle.
"""

import ack_alerts as _ack_alerts_module

_ACK_ALERT_MARKERS = _ack_alerts_module._ACK_ALERT_MARKERS
acknowledgement_alert_candidates = (
    _ack_alerts_module.acknowledgement_alert_candidates
)
mark_acknowledgement_alerted = (
    _ack_alerts_module.mark_acknowledgement_alerted
)
guard_notice_pending = _ack_alerts_module.guard_notice_pending
dismiss_guard_notice = _ack_alerts_module.dismiss_guard_notice
set_acknowledgement_materiality = (
    _ack_alerts_module.set_acknowledgement_materiality
)
