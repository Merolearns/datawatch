"""Lifecycle bindings (track TV).

The track FN group of the acks facade lives here: the
seventeen names acks binds from ack_lifecycle (the
snapshot history recorder, the provisional reader, the
legacy backfill and its confirm, adjust, and rollback
flow, the provisional expiry pair, the review deadline
set, alert, snooze, and clear steps, the dataset archive
setter, the review queue, the near-ceiling list, the
upcoming expiries list, and the latest warning groups
reader). acks re-exports every name here so existing
callers are unchanged, and store keeps resolving them
through acks; the identity chain leaf to canonical to
acks to store holds at every hop. Patch the bodies in
their canonical modules (ack_review_deadline,
ack_provisional_confirm, ack_backfill, ack_provisional,
ack_provisional_expiry, ack_review, ack_archive,
ack_queues, and ack_latest_groups), reached through
ack_lifecycle; this module only binds the identical
objects. Patching a name here or on acks replaces only
that facade binding and does not rebind the others.
Leaf module: imports ack_lifecycle only. The full
transitive closure of ack_lifecycle (ack_active,
ack_archive, ack_backfill, ack_backfill_record,
ack_cadence, ack_core, ack_deviation, ack_growth,
ack_latest_groups, ack_matcher and its leaves,
ack_provisional, ack_provisional_confirm,
ack_provisional_expiry, ack_queues, ack_review,
ack_review_deadline, audit, dbconn, and timeutil) never
imports acks or store, so no cycle.
"""

import ack_lifecycle as _ack_lifecycle_module

_record_snapshot_history = (
    _ack_lifecycle_module._record_snapshot_history
)
_provisional_ack = _ack_lifecycle_module._provisional_ack
backfill_legacy_acknowledgements = (
    _ack_lifecycle_module.backfill_legacy_acknowledgements
)
confirm_backfill_acknowledgement = (
    _ack_lifecycle_module.confirm_backfill_acknowledgement
)
adjust_backfill_acknowledgement = (
    _ack_lifecycle_module.adjust_backfill_acknowledgement
)
rollback_backfill_acknowledgement = (
    _ack_lifecycle_module.rollback_backfill_acknowledgement
)
provisional_backfills_expiring = (
    _ack_lifecycle_module.provisional_backfills_expiring
)
confirm_expired_provisional_backfills = (
    _ack_lifecycle_module.confirm_expired_provisional_backfills
)
set_ack_review_deadline = (
    _ack_lifecycle_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_lifecycle_module.mark_ack_review_alerted
)
snooze_ack_review_deadline = (
    _ack_lifecycle_module.snooze_ack_review_deadline
)
clear_ack_review_deadline = (
    _ack_lifecycle_module.clear_ack_review_deadline
)
set_dataset_archived = _ack_lifecycle_module.set_dataset_archived
ack_review_queue = _ack_lifecycle_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_lifecycle_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = _ack_lifecycle_module.upcoming_ack_expiries
latest_warning_groups = _ack_lifecycle_module.latest_warning_groups
