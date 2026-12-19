"""Warning acknowledgement lifecycle (track FN acks split).

Extracted verbatim from acks.py. Legacy backfill lives in
ack_backfill.py (track LQ), its provisional
confirm/adjust/rollback flow in ack_provisional.py
(track IA), and provisional expiry in
ack_provisional_expiry.py (track KE). Review deadlines,
archive, and queues live in ack_review.py (track GP). acks
re-exports every name here so existing callers are
unchanged; patch each name in its canonical home module.
Leaf module: imports ack_core, ack_matcher, ack_review,
ack_backfill, ack_provisional, ack_provisional_expiry,
audit, and the standard library only.
"""

import audit as _audit_module

_audit = _audit_module._audit

import ack_core as _ack_core_module
ACK_SNAPSHOT_HISTORY_KEEP = (
    _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
)
MAX_ACK_CEILING = _ack_core_module.MAX_ACK_CEILING
MAX_ACK_DEVIATION_BOUND = (
    _ack_core_module.MAX_ACK_DEVIATION_BOUND
)
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
_connect = _ack_core_module._connect
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
_owned_dataset = _ack_core_module._owned_dataset
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)
_utc_now = _ack_core_module._utc_now
ack_cadence_windows = _ack_core_module.ack_cadence_windows
ack_ceiling_for = _ack_core_module.ack_ceiling_for
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_review_paused = _ack_core_module.ack_review_paused
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot

import ack_matcher as _ack_matcher_module
_ack_is_active = _ack_matcher_module._ack_is_active
_ack_status = _ack_matcher_module._ack_status





# Track GP: snapshot history, review deadlines, archive, and
# queues live in ack_review.py; re-exported here so every
# existing caller is unchanged. Patch them in ack_review.
import ack_review as _ack_review_module
_record_snapshot_history = (
    _ack_review_module._record_snapshot_history
)
set_ack_review_deadline = (
    _ack_review_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_review_module.mark_ack_review_alerted
)
snooze_ack_review_deadline = (
    _ack_review_module.snooze_ack_review_deadline
)
clear_ack_review_deadline = (
    _ack_review_module.clear_ack_review_deadline
)
set_dataset_archived = _ack_review_module.set_dataset_archived
ack_review_queue = _ack_review_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_review_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = _ack_review_module.upcoming_ack_expiries
latest_warning_groups = _ack_review_module.latest_warning_groups

# Track LQ: legacy backfill lives in ack_backfill.py;
# re-exported here so every existing caller is unchanged.
# Patch it in ack_backfill, the canonical home.
import ack_backfill as _ack_backfill_module
backfill_legacy_acknowledgements = (
    _ack_backfill_module.backfill_legacy_acknowledgements
)


# Track IA: provisional owner actions live in
# ack_provisional.py; re-exported here so every existing
# caller is unchanged. Patch them in ack_provisional.
import ack_provisional as _ack_provisional_module
_provisional_ack = _ack_provisional_module._provisional_ack
confirm_backfill_acknowledgement = (
    _ack_provisional_module.confirm_backfill_acknowledgement
)
adjust_backfill_acknowledgement = (
    _ack_provisional_module.adjust_backfill_acknowledgement
)
rollback_backfill_acknowledgement = (
    _ack_provisional_module.rollback_backfill_acknowledgement
)



# Track KE: provisional expiry lives in
# ack_provisional_expiry.py; re-exported here so every
# existing caller is unchanged. Patch them in
# ack_provisional_expiry.
import ack_provisional_expiry as _ack_provisional_expiry_module
provisional_backfills_expiring = (
    _ack_provisional_expiry_module.provisional_backfills_expiring
)
confirm_expired_provisional_backfills = (
    _ack_provisional_expiry_module
    .confirm_expired_provisional_backfills
)
