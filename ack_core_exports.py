"""Core constants and pure helper bindings (track TZ).

The track FI group of the acks facade lives here: the
constants and pure helpers acks binds from ack_core (the
connection and clock aliases, the sample-contract and
owned-dataset helpers, the scope, growth, deviation,
cadence, materiality, and history constants, and the legacy
and review-pause predicates). acks re-exports every name
here so existing callers are unchanged, and store keeps
resolving them through acks; the identity chain leaf to
acks to store holds at every hop, including the shared
_ACK_RULE_TO_SEVERITY_KIND dict and the
NUMERIC_AGGREGATE_RULES frozenset. Patch the constants and
bodies in ack_core, the canonical module (and in
ack_cadence, ack_growth, and ack_deviation for the names
ack_core itself re-exports); this module only binds the
identical objects. Patch asymmetry: patching a name on
ack_core_exports or on acks replaces only that facade
binding and does not rebind the others. Leaf module:
imports ack_core only; ack_core does not import acks, so
no cycle.
"""

import ack_core as _ack_core_module

REFILL_SLOT_ORPHAN_DAYS = _ack_core_module.REFILL_SLOT_ORPHAN_DAYS
_utc_now = _ack_core_module._utc_now
_connect = _ack_core_module._connect
_is_sample_contract = _ack_core_module._is_sample_contract
_is_sample_contract_json = _ack_core_module._is_sample_contract_json
_owned_dataset = _ack_core_module._owned_dataset
ACK_SCOPES = _ack_core_module.ACK_SCOPES
MAX_ACTIVE_ACKNOWLEDGEMENTS = _ack_core_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
MAX_ACK_NOTE = _ack_core_module.MAX_ACK_NOTE
ACK_GROWTH_MULTIPLIER = _ack_core_module.ACK_GROWTH_MULTIPLIER
ACK_GROWTH_HEADROOM = _ack_core_module.ACK_GROWTH_HEADROOM
MAX_ACK_CEILING = _ack_core_module.MAX_ACK_CEILING
ACK_EXPIRY_WARNING_DAYS = _ack_core_module.ACK_EXPIRY_WARNING_DAYS
ACK_ALERT_RECENT_DAYS = _ack_core_module.ACK_ALERT_RECENT_DAYS
ACK_NEAR_CEILING_SHARE = _ack_core_module.ACK_NEAR_CEILING_SHARE
MAX_ACK_AGGREGATE_CAP = _ack_core_module.MAX_ACK_AGGREGATE_CAP
ACK_DEVIATION_MULTIPLIER = _ack_core_module.ACK_DEVIATION_MULTIPLIER
ACK_DEVIATION_FLOOR = _ack_core_module.ACK_DEVIATION_FLOOR
MAX_ACK_DEVIATION_BOUND = _ack_core_module.MAX_ACK_DEVIATION_BOUND
NUMERIC_AGGREGATE_RULES = _ack_core_module.NUMERIC_AGGREGATE_RULES
MAX_ACK_MATERIALITY_PERCENT = _ack_core_module.MAX_ACK_MATERIALITY_PERCENT
ACK_MATCHED_HISTORY_KEEP = _ack_core_module.ACK_MATCHED_HISTORY_KEEP
ACK_MATCHED_TREND_SHOW = _ack_core_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = _ack_core_module.ACK_SNAPSHOT_HISTORY_SHOW
ACK_SNAPSHOT_HISTORY_KEEP = _ack_core_module.ACK_SNAPSHOT_HISTORY_KEEP
ACK_BACKFILL_PROVISIONAL_DAYS = _ack_core_module.ACK_BACKFILL_PROVISIONAL_DAYS
ACK_REVIEW_DEADLINE_DAYS = _ack_core_module.ACK_REVIEW_DEADLINE_DAYS
ACK_REVIEW_WARNING_DAYS = _ack_core_module.ACK_REVIEW_WARNING_DAYS
ACK_PROVISIONAL_MAX_DAYS = _ack_core_module.ACK_PROVISIONAL_MAX_DAYS
ACK_REVIEW_MAX_DAYS = _ack_core_module.ACK_REVIEW_MAX_DAYS
ACK_CADENCE_HEADROOM_DAYS = _ack_core_module.ACK_CADENCE_HEADROOM_DAYS
MAX_EXPECTED_INTERVAL_DAYS = _ack_core_module.MAX_EXPECTED_INTERVAL_DAYS
ack_window_days = _ack_core_module.ack_window_days
dataset_delivery_interval_days = _ack_core_module.dataset_delivery_interval_days
ack_cadence_windows = _ack_core_module.ack_cadence_windows
cadence_basis_snapshot = _ack_core_module.cadence_basis_snapshot
_parse_cadence_basis = _ack_core_module._parse_cadence_basis
ack_near_ceiling = _ack_core_module.ack_near_ceiling
ack_ceiling_for = _ack_core_module.ack_ceiling_for
_decimal_or_none = _ack_core_module._decimal_or_none
_decimal_text = _ack_core_module._decimal_text
ack_deviation_bound_for = _ack_core_module.ack_deviation_bound_for
_parse_deviation_bounds_by_group = (
    _ack_core_module._parse_deviation_bounds_by_group
)
_deviation_bounds_by_group_text = (
    _ack_core_module._deviation_bounds_by_group_text
)
ack_aggregate_cap_for = _ack_core_module.ack_aggregate_cap_for
ack_is_legacy = _ack_core_module.ack_is_legacy
ack_review_paused = _ack_core_module.ack_review_paused
ack_aggregate_deviation_cap_for = (
    _ack_core_module.ack_aggregate_deviation_cap_for
)
_ACK_RULE_TO_SEVERITY_KIND = _ack_core_module._ACK_RULE_TO_SEVERITY_KIND
