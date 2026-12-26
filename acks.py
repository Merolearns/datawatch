"""Warning acknowledgements (track EK store split phase 2).

Extracted verbatim from store.py; store re-exports every name here
so existing callers are unchanged. Constants and pure helpers live
in ack_core.py (track FI, bound through
ack_core_exports.py, track TZ), allocation/refill in
ack_allocation.py (track FJ, bound through
ack_allocation_exports.py, track TS), and the matcher in
ack_matcher.py (track FL, bound through
ack_matcher_exports.py, track TT), lifecycle/backfill in
ack_lifecycle.py (track FN, bound through
ack_lifecycle_exports.py, track TV), and create/list/revoke in
ack_create.py (track FP, bound through
ack_create_exports.py, track TX), and ceiling/deviation/claim in
ack_ceiling.py (track FR, bound through
ack_ceiling_exports.py, track TN), alert candidates, guard
notice, and materiality in ack_alerts.py (track FT, bound
through ack_alert_exports.py, track TQ), and
the schema in ack_schema.py (track JZ, bound through
ack_schema_exports.py, track UB), re-exported below;
patch them there. Leaf module: imports ack_core_exports,
ack_allocation_exports, ack_matcher_exports,
ack_lifecycle_exports, ack_create_exports, ack_ceiling_exports,
ack_alert_exports, ack_schema_exports, and the standard
library only.
"""


# Track FI: constants and pure helpers live in ack_core.py.
# Track TZ: the binding group lives in
# ack_core_exports.py; re-exported here so every
# existing caller is unchanged. Patch the constants
# and bodies in ack_core, the canonical module (and
# in ack_cadence, ack_growth, and ack_deviation for
# the names ack_core itself re-exports).
import ack_core_exports as _ack_core_exports_module
REFILL_SLOT_ORPHAN_DAYS = _ack_core_exports_module.REFILL_SLOT_ORPHAN_DAYS
_utc_now = _ack_core_exports_module._utc_now
_connect = _ack_core_exports_module._connect
_is_sample_contract = _ack_core_exports_module._is_sample_contract
_is_sample_contract_json = _ack_core_exports_module._is_sample_contract_json
_owned_dataset = _ack_core_exports_module._owned_dataset
ACK_SCOPES = _ack_core_exports_module.ACK_SCOPES
MAX_ACTIVE_ACKNOWLEDGEMENTS = _ack_core_exports_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
MAX_ACK_NOTE = _ack_core_exports_module.MAX_ACK_NOTE
ACK_GROWTH_MULTIPLIER = _ack_core_exports_module.ACK_GROWTH_MULTIPLIER
ACK_GROWTH_HEADROOM = _ack_core_exports_module.ACK_GROWTH_HEADROOM
MAX_ACK_CEILING = _ack_core_exports_module.MAX_ACK_CEILING
ACK_EXPIRY_WARNING_DAYS = _ack_core_exports_module.ACK_EXPIRY_WARNING_DAYS
ACK_ALERT_RECENT_DAYS = _ack_core_exports_module.ACK_ALERT_RECENT_DAYS
ACK_NEAR_CEILING_SHARE = _ack_core_exports_module.ACK_NEAR_CEILING_SHARE
MAX_ACK_AGGREGATE_CAP = _ack_core_exports_module.MAX_ACK_AGGREGATE_CAP
ACK_DEVIATION_MULTIPLIER = _ack_core_exports_module.ACK_DEVIATION_MULTIPLIER
ACK_DEVIATION_FLOOR = _ack_core_exports_module.ACK_DEVIATION_FLOOR
MAX_ACK_DEVIATION_BOUND = _ack_core_exports_module.MAX_ACK_DEVIATION_BOUND
NUMERIC_AGGREGATE_RULES = _ack_core_exports_module.NUMERIC_AGGREGATE_RULES
MAX_ACK_MATERIALITY_PERCENT = _ack_core_exports_module.MAX_ACK_MATERIALITY_PERCENT
ACK_MATCHED_HISTORY_KEEP = _ack_core_exports_module.ACK_MATCHED_HISTORY_KEEP
ACK_MATCHED_TREND_SHOW = _ack_core_exports_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = _ack_core_exports_module.ACK_SNAPSHOT_HISTORY_SHOW
ACK_SNAPSHOT_HISTORY_KEEP = _ack_core_exports_module.ACK_SNAPSHOT_HISTORY_KEEP
ACK_BACKFILL_PROVISIONAL_DAYS = _ack_core_exports_module.ACK_BACKFILL_PROVISIONAL_DAYS
ACK_REVIEW_DEADLINE_DAYS = _ack_core_exports_module.ACK_REVIEW_DEADLINE_DAYS
ACK_REVIEW_WARNING_DAYS = _ack_core_exports_module.ACK_REVIEW_WARNING_DAYS
ACK_PROVISIONAL_MAX_DAYS = _ack_core_exports_module.ACK_PROVISIONAL_MAX_DAYS
ACK_REVIEW_MAX_DAYS = _ack_core_exports_module.ACK_REVIEW_MAX_DAYS
ACK_CADENCE_HEADROOM_DAYS = _ack_core_exports_module.ACK_CADENCE_HEADROOM_DAYS
MAX_EXPECTED_INTERVAL_DAYS = _ack_core_exports_module.MAX_EXPECTED_INTERVAL_DAYS
ack_window_days = _ack_core_exports_module.ack_window_days
dataset_delivery_interval_days = _ack_core_exports_module.dataset_delivery_interval_days
ack_cadence_windows = _ack_core_exports_module.ack_cadence_windows
cadence_basis_snapshot = _ack_core_exports_module.cadence_basis_snapshot
_parse_cadence_basis = _ack_core_exports_module._parse_cadence_basis
ack_near_ceiling = _ack_core_exports_module.ack_near_ceiling
ack_ceiling_for = _ack_core_exports_module.ack_ceiling_for
_decimal_or_none = _ack_core_exports_module._decimal_or_none
_decimal_text = _ack_core_exports_module._decimal_text
ack_deviation_bound_for = _ack_core_exports_module.ack_deviation_bound_for
_parse_deviation_bounds_by_group = _ack_core_exports_module._parse_deviation_bounds_by_group
_deviation_bounds_by_group_text = _ack_core_exports_module._deviation_bounds_by_group_text
ack_aggregate_cap_for = _ack_core_exports_module.ack_aggregate_cap_for
ack_is_legacy = _ack_core_exports_module.ack_is_legacy
ack_review_paused = _ack_core_exports_module.ack_review_paused
ack_aggregate_deviation_cap_for = _ack_core_exports_module.ack_aggregate_deviation_cap_for
_ACK_RULE_TO_SEVERITY_KIND = _ack_core_exports_module._ACK_RULE_TO_SEVERITY_KIND

# Track FJ: allocation and refill live in ack_allocation.py.
# Track TS: the binding group lives in
# ack_allocation_exports.py; re-exported here so every
# existing caller is unchanged. Patch the bodies in
# ack_allocation, ack_refill, and ack_matched_counts, the
# canonical modules.
import ack_allocation_exports as _ack_allocation_exports_module
set_ack_aggregate_cap = (
    _ack_allocation_exports_module.set_ack_aggregate_cap
)
ack_refill_slot_times = (
    _ack_allocation_exports_module.ack_refill_slot_times
)
ack_refill_queue = _ack_allocation_exports_module.ack_refill_queue
expire_orphan_refill_slots = (
    _ack_allocation_exports_module.expire_orphan_refill_slots
)
record_ack_matched_counts = (
    _ack_allocation_exports_module.record_ack_matched_counts
)
set_ack_aggregate_deviation_cap = (
    _ack_allocation_exports_module.set_ack_aggregate_deviation_cap
)

# Track FL: the matcher lives in ack_matcher.py.
# Track TT: the binding group lives in
# ack_matcher_exports.py; re-exported here so every
# existing caller is unchanged. Patch the bodies in
# ack_active and ack_matcher_factory, the canonical
# modules, reached through ack_matcher.
import ack_matcher_exports as _ack_matcher_exports_module
_ack_status = _ack_matcher_exports_module._ack_status
_ack_is_active = _ack_matcher_exports_module._ack_is_active
active_warning_acknowledgements = (
    _ack_matcher_exports_module.active_warning_acknowledgements
)
warning_acknowledgement_matcher = (
    _ack_matcher_exports_module.warning_acknowledgement_matcher
)

# Track FN: lifecycle and backfill live in ack_lifecycle.py.
# Track TV: the binding group lives in
# ack_lifecycle_exports.py; re-exported here so every
# existing caller is unchanged. Patch the bodies in their
# canonical modules, reached through ack_lifecycle.
import ack_lifecycle_exports as _ack_lifecycle_exports_module
_record_snapshot_history = (
    _ack_lifecycle_exports_module._record_snapshot_history
)
_provisional_ack = _ack_lifecycle_exports_module._provisional_ack
backfill_legacy_acknowledgements = (
    _ack_lifecycle_exports_module.backfill_legacy_acknowledgements
)
confirm_backfill_acknowledgement = (
    _ack_lifecycle_exports_module.confirm_backfill_acknowledgement
)
adjust_backfill_acknowledgement = (
    _ack_lifecycle_exports_module.adjust_backfill_acknowledgement
)
rollback_backfill_acknowledgement = (
    _ack_lifecycle_exports_module.rollback_backfill_acknowledgement
)
provisional_backfills_expiring = (
    _ack_lifecycle_exports_module.provisional_backfills_expiring
)
confirm_expired_provisional_backfills = (
    _ack_lifecycle_exports_module
    .confirm_expired_provisional_backfills
)
set_ack_review_deadline = (
    _ack_lifecycle_exports_module.set_ack_review_deadline
)
mark_ack_review_alerted = (
    _ack_lifecycle_exports_module.mark_ack_review_alerted
)
snooze_ack_review_deadline = (
    _ack_lifecycle_exports_module.snooze_ack_review_deadline
)
clear_ack_review_deadline = (
    _ack_lifecycle_exports_module.clear_ack_review_deadline
)
set_dataset_archived = (
    _ack_lifecycle_exports_module.set_dataset_archived
)
ack_review_queue = _ack_lifecycle_exports_module.ack_review_queue
near_ceiling_acknowledgements = (
    _ack_lifecycle_exports_module.near_ceiling_acknowledgements
)
upcoming_ack_expiries = (
    _ack_lifecycle_exports_module.upcoming_ack_expiries
)
latest_warning_groups = (
    _ack_lifecycle_exports_module.latest_warning_groups
)

# Track FP: create/list/revoke live in ack_create.py.
# Track TX: the binding group lives in
# ack_create_exports.py; re-exported here so every
# existing caller is unchanged. Patch the bodies in
# ack_attribution, ack_create_perform, and
# ack_list_revoke, the canonical modules, reached
# through ack_create.
import ack_create_exports as _ack_create_exports_module
_cross_rule_attributed_columns = (
    _ack_create_exports_module._cross_rule_attributed_columns
)
_warning_group_is_acknowledgeable = (
    _ack_create_exports_module._warning_group_is_acknowledgeable
)
create_warning_acknowledgement = (
    _ack_create_exports_module.create_warning_acknowledgement
)
list_warning_acknowledgements = (
    _ack_create_exports_module.list_warning_acknowledgements
)
revoke_warning_acknowledgement = (
    _ack_create_exports_module.revoke_warning_acknowledgement
)

# Track TN: the ceiling/deviation/claim/renewal binding
# group lives in ack_ceiling_exports.py; re-exported here so
# every existing caller is unchanged. Patch the bodies in
# ack_ceiling, ack_next_delivery, and ack_renewal, the
# canonical modules.
import ack_ceiling_exports as _ack_ceiling_exports_module
raise_acknowledgement_ceiling = (
    _ack_ceiling_exports_module.raise_acknowledgement_ceiling
)
raise_acknowledgement_deviation_bound = (
    _ack_ceiling_exports_module.raise_acknowledgement_deviation_bound
)
claim_next_delivery_acknowledgements = (
    _ack_ceiling_exports_module.claim_next_delivery_acknowledgements
)
consume_next_delivery_acknowledgements = (
    _ack_ceiling_exports_module.consume_next_delivery_acknowledgements
)
renew_acknowledgement = (
    _ack_ceiling_exports_module.renew_acknowledgement
)


# Track JZ: acknowledgement schema lives in ack_schema.py.
# Track UB: the binding group lives in
# ack_schema_exports.py; re-exported here so every
# existing caller is unchanged. Patch the body in
# ack_schema, the canonical module.
import ack_schema_exports as _ack_schema_exports_module
_init_warning_acknowledgements = (
    _ack_schema_exports_module._init_warning_acknowledgements
)




# Track FT: alert candidates, guard notice, and materiality
# live in ack_alerts.py. Track TQ: the binding group lives
# in ack_alert_exports.py; re-exported here so every
# existing caller is unchanged. Patch them in ack_alerts,
# the canonical module.
import ack_alert_exports as _ack_alert_exports_module
_ACK_ALERT_MARKERS = _ack_alert_exports_module._ACK_ALERT_MARKERS
acknowledgement_alert_candidates = (
    _ack_alert_exports_module.acknowledgement_alert_candidates
)
mark_acknowledgement_alerted = (
    _ack_alert_exports_module.mark_acknowledgement_alerted
)
guard_notice_pending = _ack_alert_exports_module.guard_notice_pending
dismiss_guard_notice = _ack_alert_exports_module.dismiss_guard_notice
set_acknowledgement_materiality = (
    _ack_alert_exports_module.set_acknowledgement_materiality
)
