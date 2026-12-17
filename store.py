import json
from datetime import datetime, timedelta

import audit as _audit_module
import dbconn
import engine
import reauth as _reauth_module
import signing as _signing_module
import timeutil


# Track EP: canonical helper, aliased so callers are unchanged.
_utc_now = timeutil.utc_now_iso


# Track EI store split: audit writer and webhook signing live in leaf
# modules; re-exported here so every existing caller is unchanged.
_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table
_EPHEMERAL_SIGNING_SALT = _signing_module._EPHEMERAL_SIGNING_SALT
_signing_keys = _signing_module._signing_keys
_signing_keystream = _signing_module._signing_keystream
_encrypt_signing_secret = _signing_module._encrypt_signing_secret
_decrypt_signing_secret = _signing_module._decrypt_signing_secret
signing_secret_fingerprint = _signing_module.signing_secret_fingerprint
SigningStateChanged = _signing_module.SigningStateChanged
SIGNING_OVERLAP_CHOICES = _signing_module.SIGNING_OVERLAP_CHOICES
SIGNING_PURGE_BATCH = _signing_module.SIGNING_PURGE_BATCH
SIGNING_PURGE_INTERRUPTED_SECONDS = (
    _signing_module.SIGNING_PURGE_INTERRUPTED_SECONDS
)
SIGNING_PURGE_MAX_RETRIES = _signing_module.SIGNING_PURGE_MAX_RETRIES
SIGNING_PURGE_STUCK_SECONDS = _signing_module.SIGNING_PURGE_STUCK_SECONDS
_signing_moment = _signing_module._signing_moment
_ensure_signing_columns = _signing_module._ensure_signing_columns
_purge_expired_overlap = _signing_module._purge_expired_overlap
_ensure_signing_purge_meta = _signing_module._ensure_signing_purge_meta
_record_signing_purge_start = _signing_module._record_signing_purge_start
_record_signing_purge_progress = (
    _signing_module._record_signing_purge_progress
)
_record_signing_purge_run = _signing_module._record_signing_purge_run
purge_expired_signing_overlaps = (
    _signing_module.purge_expired_signing_overlaps
)
signing_overlap_counts = _signing_module.signing_overlap_counts
signing_overlap_purge_status = _signing_module.signing_overlap_purge_status
_signing_row = _signing_module._signing_row
set_webhook_signing_secret = _signing_module.set_webhook_signing_secret
get_webhook_signing_secret = _signing_module.get_webhook_signing_secret
get_webhook_signing_secrets = _signing_module.get_webhook_signing_secrets
webhook_signing_status = _signing_module.webhook_signing_status
end_webhook_signing_overlap = _signing_module.end_webhook_signing_overlap
revoke_webhook_signing_secret = _signing_module.revoke_webhook_signing_secret

# Track EK store split phase 2: warning acknowledgements live in
# acks.py; re-exported here so every existing caller is unchanged.
import acks as _acks_module
REFILL_SLOT_ORPHAN_DAYS = _acks_module.REFILL_SLOT_ORPHAN_DAYS
_is_sample_contract = _acks_module._is_sample_contract
_is_sample_contract_json = _acks_module._is_sample_contract_json
_owned_dataset = _acks_module._owned_dataset
ACK_SCOPES = _acks_module.ACK_SCOPES
MAX_ACTIVE_ACKNOWLEDGEMENTS = _acks_module.MAX_ACTIVE_ACKNOWLEDGEMENTS
MAX_ACK_NOTE = _acks_module.MAX_ACK_NOTE
ACK_GROWTH_MULTIPLIER = _acks_module.ACK_GROWTH_MULTIPLIER
ACK_GROWTH_HEADROOM = _acks_module.ACK_GROWTH_HEADROOM
MAX_ACK_CEILING = _acks_module.MAX_ACK_CEILING
ACK_EXPIRY_WARNING_DAYS = _acks_module.ACK_EXPIRY_WARNING_DAYS
ACK_ALERT_RECENT_DAYS = _acks_module.ACK_ALERT_RECENT_DAYS
ACK_NEAR_CEILING_SHARE = _acks_module.ACK_NEAR_CEILING_SHARE
MAX_ACK_AGGREGATE_CAP = _acks_module.MAX_ACK_AGGREGATE_CAP
ACK_DEVIATION_MULTIPLIER = _acks_module.ACK_DEVIATION_MULTIPLIER
ACK_DEVIATION_FLOOR = _acks_module.ACK_DEVIATION_FLOOR
MAX_ACK_DEVIATION_BOUND = _acks_module.MAX_ACK_DEVIATION_BOUND
NUMERIC_AGGREGATE_RULES = _acks_module.NUMERIC_AGGREGATE_RULES
MAX_ACK_MATERIALITY_PERCENT = _acks_module.MAX_ACK_MATERIALITY_PERCENT
ACK_MATCHED_HISTORY_KEEP = _acks_module.ACK_MATCHED_HISTORY_KEEP
ACK_MATCHED_TREND_SHOW = _acks_module.ACK_MATCHED_TREND_SHOW
ACK_SNAPSHOT_HISTORY_SHOW = _acks_module.ACK_SNAPSHOT_HISTORY_SHOW
ACK_SNAPSHOT_HISTORY_KEEP = _acks_module.ACK_SNAPSHOT_HISTORY_KEEP
ACK_BACKFILL_PROVISIONAL_DAYS = _acks_module.ACK_BACKFILL_PROVISIONAL_DAYS
ACK_REVIEW_DEADLINE_DAYS = _acks_module.ACK_REVIEW_DEADLINE_DAYS
ACK_REVIEW_WARNING_DAYS = _acks_module.ACK_REVIEW_WARNING_DAYS
ACK_PROVISIONAL_MAX_DAYS = _acks_module.ACK_PROVISIONAL_MAX_DAYS
ACK_REVIEW_MAX_DAYS = _acks_module.ACK_REVIEW_MAX_DAYS
ACK_CADENCE_HEADROOM_DAYS = _acks_module.ACK_CADENCE_HEADROOM_DAYS
MAX_EXPECTED_INTERVAL_DAYS = _acks_module.MAX_EXPECTED_INTERVAL_DAYS
ack_window_days = _acks_module.ack_window_days
dataset_delivery_interval_days = _acks_module.dataset_delivery_interval_days
ack_cadence_windows = _acks_module.ack_cadence_windows
cadence_basis_snapshot = _acks_module.cadence_basis_snapshot
_parse_cadence_basis = _acks_module._parse_cadence_basis
ack_near_ceiling = _acks_module.ack_near_ceiling
ack_ceiling_for = _acks_module.ack_ceiling_for
_decimal_or_none = _acks_module._decimal_or_none
_decimal_text = _acks_module._decimal_text
ack_deviation_bound_for = _acks_module.ack_deviation_bound_for
_parse_deviation_bounds_by_group = _acks_module._parse_deviation_bounds_by_group
_deviation_bounds_by_group_text = _acks_module._deviation_bounds_by_group_text
ack_aggregate_cap_for = _acks_module.ack_aggregate_cap_for
ack_is_legacy = _acks_module.ack_is_legacy
ack_review_paused = _acks_module.ack_review_paused
ack_aggregate_deviation_cap_for = _acks_module.ack_aggregate_deviation_cap_for
_ACK_RULE_TO_SEVERITY_KIND = _acks_module._ACK_RULE_TO_SEVERITY_KIND
_init_warning_acknowledgements = _acks_module._init_warning_acknowledgements
_ack_status = _acks_module._ack_status
_ack_is_active = _acks_module._ack_is_active
_cross_rule_attributed_columns = _acks_module._cross_rule_attributed_columns
_warning_group_is_acknowledgeable = _acks_module._warning_group_is_acknowledgeable
create_warning_acknowledgement = _acks_module.create_warning_acknowledgement
_record_snapshot_history = _acks_module._record_snapshot_history
list_warning_acknowledgements = _acks_module.list_warning_acknowledgements
revoke_warning_acknowledgement = _acks_module.revoke_warning_acknowledgement
active_warning_acknowledgements = _acks_module.active_warning_acknowledgements
warning_acknowledgement_matcher = _acks_module.warning_acknowledgement_matcher
raise_acknowledgement_ceiling = _acks_module.raise_acknowledgement_ceiling
raise_acknowledgement_deviation_bound = _acks_module.raise_acknowledgement_deviation_bound
set_ack_aggregate_cap = _acks_module.set_ack_aggregate_cap
claim_next_delivery_acknowledgements = _acks_module.claim_next_delivery_acknowledgements
consume_next_delivery_acknowledgements = _acks_module.consume_next_delivery_acknowledgements
renew_acknowledgement = _acks_module.renew_acknowledgement
_ACK_ALERT_MARKERS = _acks_module._ACK_ALERT_MARKERS
acknowledgement_alert_candidates = _acks_module.acknowledgement_alert_candidates
mark_acknowledgement_alerted = _acks_module.mark_acknowledgement_alerted
ack_refill_slot_times = _acks_module.ack_refill_slot_times
ack_refill_queue = _acks_module.ack_refill_queue
expire_orphan_refill_slots = _acks_module.expire_orphan_refill_slots
guard_notice_pending = _acks_module.guard_notice_pending
dismiss_guard_notice = _acks_module.dismiss_guard_notice
record_ack_matched_counts = _acks_module.record_ack_matched_counts
set_acknowledgement_materiality = _acks_module.set_acknowledgement_materiality
backfill_legacy_acknowledgements = _acks_module.backfill_legacy_acknowledgements
_provisional_ack = _acks_module._provisional_ack
confirm_backfill_acknowledgement = _acks_module.confirm_backfill_acknowledgement
adjust_backfill_acknowledgement = _acks_module.adjust_backfill_acknowledgement
rollback_backfill_acknowledgement = _acks_module.rollback_backfill_acknowledgement
provisional_backfills_expiring = _acks_module.provisional_backfills_expiring
confirm_expired_provisional_backfills = _acks_module.confirm_expired_provisional_backfills
set_ack_review_deadline = _acks_module.set_ack_review_deadline
mark_ack_review_alerted = _acks_module.mark_ack_review_alerted
snooze_ack_review_deadline = _acks_module.snooze_ack_review_deadline
clear_ack_review_deadline = _acks_module.clear_ack_review_deadline
set_dataset_archived = _acks_module.set_dataset_archived
set_ack_aggregate_deviation_cap = _acks_module.set_ack_aggregate_deviation_cap
ack_review_queue = _acks_module.ack_review_queue
near_ceiling_acknowledgements = _acks_module.near_ceiling_acknowledgements
upcoming_ack_expiries = _acks_module.upcoming_ack_expiries
latest_warning_groups = _acks_module.latest_warning_groups

# Track EM store split: ops re-auth lives in a leaf module;
# re-exported here so every existing caller is unchanged.
OPS_REAUTH_LIMIT = _reauth_module.OPS_REAUTH_LIMIT
OPS_REAUTH_IP_LIMIT = _reauth_module.OPS_REAUTH_IP_LIMIT
OPS_REAUTH_GLOBAL_LIMIT = _reauth_module.OPS_REAUTH_GLOBAL_LIMIT
OPS_REAUTH_WINDOW_SECONDS = _reauth_module.OPS_REAUTH_WINDOW_SECONDS
OPS_REAUTH_RESERVATION_LEASE_SECONDS = _reauth_module.OPS_REAUTH_RESERVATION_LEASE_SECONDS
OPS_REAUTH_INFLIGHT_ADMIN_LIMIT = _reauth_module.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
OPS_REAUTH_INFLIGHT_IP_LIMIT = _reauth_module.OPS_REAUTH_INFLIGHT_IP_LIMIT
OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT = _reauth_module.OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT
OPS_REAUTH_CYCLE_FREE_LIMIT = _reauth_module.OPS_REAUTH_CYCLE_FREE_LIMIT
OPS_REAUTH_RESERVATION_MAX_SECONDS = _reauth_module.OPS_REAUTH_RESERVATION_MAX_SECONDS
_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_purge_ops_reauth_rows = _reauth_module._purge_ops_reauth_rows
_ops_reauth_moment = _reauth_module._ops_reauth_moment
ops_reauth_locked = _reauth_module.ops_reauth_locked
ops_reauth_failures_in_window = _reauth_module.ops_reauth_failures_in_window
ops_reauth_spray_locked = _reauth_module.ops_reauth_spray_locked
record_ops_reauth_failure = _reauth_module.record_ops_reauth_failure
heartbeat_ops_reauth_reservation = _reauth_module.heartbeat_ops_reauth_reservation
release_ops_reauth_attempt = _reauth_module.release_ops_reauth_attempt
confirm_ops_reauth_failure = _reauth_module.confirm_ops_reauth_failure
purge_ops_reauth_failures = _reauth_module.purge_ops_reauth_failures
settle_interrupted_reservations = _reauth_module.settle_interrupted_reservations
ops_reauth_inflight = _reauth_module.ops_reauth_inflight
ops_reauth_inflight_scope = _reauth_module.ops_reauth_inflight_scope
reset_ops_reauth_failures = _reauth_module.reset_ops_reauth_failures
audit_ops_reauth_failure = _reauth_module.audit_ops_reauth_failure
audit_ops_reauth_spray_lock = _reauth_module.audit_ops_reauth_spray_lock
audit_ops_reauth_inflight_refusal = _reauth_module.audit_ops_reauth_inflight_refusal

# Track EN store split phase 4: group rename lives in a leaf
# module; re-exported here so every existing caller is unchanged.
import group_rename as _group_rename_module
MAX_RENAME_TRANSITION_DELIVERIES = _group_rename_module.MAX_RENAME_TRANSITION_DELIVERIES
MAX_RENAME_TRANSITION_DAYS = _group_rename_module.MAX_RENAME_TRANSITION_DAYS
_init_group_rename_lifecycle = _group_rename_module._init_group_rename_lifecycle
_latest_run_source = _group_rename_module._latest_run_source
_latest_run_row = _group_rename_module._latest_run_row
dry_run_latest = _group_rename_module.dry_run_latest
_contract_headers = _group_rename_module._contract_headers
latest_group_values = _group_rename_module.latest_group_values
group_rename_suggestions = _group_rename_module.group_rename_suggestions
accept_group_rename = _group_rename_module.accept_group_rename
dismiss_group_rename = _group_rename_module.dismiss_group_rename
list_group_rename_transitions = _group_rename_module.list_group_rename_transitions
active_group_aliases = _group_rename_module.active_group_aliases
_complete_group_rename_transition = _group_rename_module._complete_group_rename_transition
record_group_rename_delivery = _group_rename_module.record_group_rename_delivery
expire_group_rename_transitions = _group_rename_module.expire_group_rename_transitions

# Track FC store split: secret rotation and create tokens live
# in a leaf module; re-exported here so every existing caller
# is unchanged. secret_tokens is canonical for patching.
import secret_tokens as _secret_tokens_module
CREATE_TOKEN_MAX_AGE = _secret_tokens_module.CREATE_TOKEN_MAX_AGE
INVALID_CREATE_TOKEN_LIMIT = _secret_tokens_module.INVALID_CREATE_TOKEN_LIMIT
INVALID_CREATE_TOKEN_WINDOW = _secret_tokens_module.INVALID_CREATE_TOKEN_WINDOW
DEFAULT_KEY_ID = _secret_tokens_module.DEFAULT_KEY_ID
DEFAULT_PREVIOUS_KEY_ID = _secret_tokens_module.DEFAULT_PREVIOUS_KEY_ID
LEGACY_FINGERPRINT_SUNSET = _secret_tokens_module.LEGACY_FINGERPRINT_SUNSET
LEGACY_TOKEN_SUNSET = _secret_tokens_module.LEGACY_TOKEN_SUNSET
valid_key_id_format = _secret_tokens_module.valid_key_id_format
PREVIOUS_SECRET_WARN_DAYS = _secret_tokens_module.PREVIOUS_SECRET_WARN_DAYS
PREVIOUS_SECRET_REFUSE_DAYS = _secret_tokens_module.PREVIOUS_SECRET_REFUSE_DAYS
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = _secret_tokens_module.PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS
PREVIOUS_OVERRIDE_ESCALATION_DAYS = _secret_tokens_module.PREVIOUS_OVERRIDE_ESCALATION_DAYS
parse_previous_since = _secret_tokens_module.parse_previous_since
previous_secret_age_days = _secret_tokens_module.previous_secret_age_days
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = _secret_tokens_module.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS
previous_override_effective = _secret_tokens_module.previous_override_effective
previous_secret_verification_allowed = _secret_tokens_module.previous_secret_verification_allowed
_previous_secret_hash = _secret_tokens_module._previous_secret_hash
record_previous_secret_sighting = _secret_tokens_module.record_previous_secret_sighting
previous_secret_first_seen = _secret_tokens_module.previous_secret_first_seen
purge_stale_previous_secret_sightings = _secret_tokens_module.purge_stale_previous_secret_sightings
claim_previous_secret_alert = _secret_tokens_module.claim_previous_secret_alert
mark_previous_secret_alert_sent = _secret_tokens_module.mark_previous_secret_alert_sent
PREVIOUS_SECRET_ALERT_SNOOZE_DAYS = _secret_tokens_module.PREVIOUS_SECRET_ALERT_SNOOZE_DAYS
snooze_previous_secret_alert = _secret_tokens_module.snooze_previous_secret_alert
void_previous_secret_alert_snooze = _secret_tokens_module.void_previous_secret_alert_snooze
previous_secret_alert_snoozed_until = _secret_tokens_module.previous_secret_alert_snoozed_until
_snoozed_until_for_hash = _secret_tokens_module._snoozed_until_for_hash
correct_previous_secret_since = _secret_tokens_module.correct_previous_secret_since
corrected_previous_secret_since = _secret_tokens_module.corrected_previous_secret_since
recent_overdue_previous_secrets = _secret_tokens_module.recent_overdue_previous_secrets
claim_combined_previous_secret_alert = _secret_tokens_module.claim_combined_previous_secret_alert
mark_combined_previous_secret_alert_sent = _secret_tokens_module.mark_combined_previous_secret_alert_sent
_previous_cutoff_logged = _secret_tokens_module._previous_cutoff_logged
previous_secret_for_verification = _secret_tokens_module.previous_secret_for_verification
previous_secret_guard = _secret_tokens_module.previous_secret_guard
key_config_error = _secret_tokens_module.key_config_error
_valid_key_id = _secret_tokens_module._valid_key_id
_secret_ring = _secret_tokens_module._secret_ring
legacy_token_accepted = _secret_tokens_module.legacy_token_accepted
legacy_fingerprint_accepted = _secret_tokens_module.legacy_fingerprint_accepted
_create_token_sig = _secret_tokens_module._create_token_sig
issue_create_token = _secret_tokens_module.issue_create_token
valid_create_token = _secret_tokens_module.valid_create_token
create_token_claimed = _secret_tokens_module.create_token_claimed
record_invalid_create_token = _secret_tokens_module.record_invalid_create_token
_canonical_payload = _secret_tokens_module._canonical_payload
_create_fingerprint = _secret_tokens_module._create_fingerprint
_keyed_create_fingerprint = _secret_tokens_module._keyed_create_fingerprint
_create_fingerprint_candidates = _secret_tokens_module._create_fingerprint_candidates
_claim_create_token = _secret_tokens_module._claim_create_token
_record_create_token = _secret_tokens_module._record_create_token
_token_key = _secret_tokens_module._token_key
add_pending_contract = _secret_tokens_module.add_pending_contract
take_pending_contract = _secret_tokens_module.take_pending_contract

# Track FD store split: account export and deletion live in a leaf
# module; re-exported here so every existing caller is unchanged.
# account_export is canonical for patching the export caps.
import account_export as _account_export_module
EXPORT_MAX_DATASETS = _account_export_module.EXPORT_MAX_DATASETS
EXPORT_MAX_RUNS_PER_DATASET = (
    _account_export_module.EXPORT_MAX_RUNS_PER_DATASET
)
EXPORT_MAX_VERSIONS_PER_DATASET = (
    _account_export_module.EXPORT_MAX_VERSIONS_PER_DATASET
)
EXPORT_MAX_MEASUREMENT_EVENTS = (
    _account_export_module.EXPORT_MAX_MEASUREMENT_EVENTS
)
EXPORT_MAX_RUNS_TOTAL = _account_export_module.EXPORT_MAX_RUNS_TOTAL
EXPORT_MAX_VERSIONS_TOTAL = (
    _account_export_module.EXPORT_MAX_VERSIONS_TOTAL
)
EXPORT_MAX_ACKS_PER_DATASET = (
    _account_export_module.EXPORT_MAX_ACKS_PER_DATASET
)
EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET = (
    _account_export_module.EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET
)
EXPORT_MAX_AUDIT_EVENTS = _account_export_module.EXPORT_MAX_AUDIT_EVENTS
EXPORT_MAX_SUPPORT_MESSAGES = (
    _account_export_module.EXPORT_MAX_SUPPORT_MESSAGES
)
EXPORT_MAX_REFILL_SLOTS_PER_DATASET = (
    _account_export_module.EXPORT_MAX_REFILL_SLOTS_PER_DATASET
)
EXPORT_PAGE_SIZES = _account_export_module.EXPORT_PAGE_SIZES
WEBHOOK_LOG_KEEP_PER_DATASET = (
    _account_export_module.WEBHOOK_LOG_KEEP_PER_DATASET
)
_delete_dataset_rows = _account_export_module._delete_dataset_rows
_export_page_meta = _account_export_module._export_page_meta
export_account = _account_export_module.export_account
delete_account = _account_export_module.delete_account


# Track FF store split: datasets, runs, schedules, and alerts live
# in a leaf module; re-exported here so every existing caller is
# unchanged. datasets is canonical for patching the quota
# constants and _utc_now.
import datasets as _datasets_module
MAX_DATASETS_PER_ACCOUNT = _datasets_module.MAX_DATASETS_PER_ACCOUNT
MAX_RUNS_PER_ACCOUNT = _datasets_module.MAX_RUNS_PER_ACCOUNT
MAX_SOURCE_BYTES_PER_ACCOUNT = _datasets_module.MAX_SOURCE_BYTES_PER_ACCOUNT
MAX_RUN_SOURCE_BYTES_PER_ACCOUNT = _datasets_module.MAX_RUN_SOURCE_BYTES_PER_ACCOUNT
QuotaExceeded = _datasets_module.QuotaExceeded
_personal_workspace_id = _datasets_module._personal_workspace_id
_check_dataset_quota = _datasets_module._check_dataset_quota
_account_run_count = _datasets_module._account_run_count
_check_run_quota = _datasets_module._check_run_quota
check_run_quota = _datasets_module.check_run_quota
_source_bytes = _datasets_module._source_bytes
check_source_quota = _datasets_module.check_source_quota
_insert_dataset = _datasets_module._insert_dataset
create_dataset = _datasets_module.create_dataset
create_dataset_once = _datasets_module.create_dataset_once
list_datasets = _datasets_module.list_datasets
dataset_health = _datasets_module.dataset_health
get_dataset = _datasets_module.get_dataset
set_pattern_blocked = _datasets_module.set_pattern_blocked
is_pattern_blocked = _datasets_module.is_pattern_blocked
save_run = _datasets_module.save_run
list_runs = _datasets_module.list_runs
get_run = _datasets_module.get_run
latest_runs = _datasets_module.latest_runs
set_last_csv = _datasets_module.set_last_csv
get_last_csv = _datasets_module.get_last_csv
upsert_schedule = _datasets_module.upsert_schedule
_add_minutes = _datasets_module._add_minutes
get_schedule = _datasets_module.get_schedule
list_due_schedules = _datasets_module.list_due_schedules
touch_schedule = _datasets_module.touch_schedule
set_alert_rules = _datasets_module.set_alert_rules
get_alert_rules = _datasets_module.get_alert_rules
recent_deliveries = _datasets_module.recent_deliveries
digest_rows = _datasets_module.digest_rows
create_alert = _datasets_module.create_alert
list_alerts = _datasets_module.list_alerts
unread_alert_count = _datasets_module.unread_alert_count
acknowledge_alert = _datasets_module.acknowledge_alert

import contracts as _contracts_module
_column_diff = _contracts_module._column_diff
update_dataset_contract = _contracts_module.update_dataset_contract
warning_allowed_suggestions = (
    _contracts_module.warning_allowed_suggestions
)
add_allowed_value = _contracts_module.add_allowed_value
list_contract_versions = _contracts_module.list_contract_versions
get_contract_version = _contracts_module.get_contract_version
_clone_payload = _contracts_module._clone_payload
clone_dataset = _contracts_module.clone_dataset
clone_dataset_once = _contracts_module.clone_dataset_once
delete_dataset = _contracts_module.delete_dataset


# Track FK store split: webhook log, email, timezone, and tags live
# in a leaf module; re-exported here so every existing caller is
# unchanged. webhook_email_tags is canonical for patching the
# constants.
import webhook_email_tags as _webhook_email_tags_module
EMAIL_TOKEN_TTL_SECONDS = _webhook_email_tags_module.EMAIL_TOKEN_TTL_SECONDS
EMAIL_TOKEN_MAX_PER_HOUR = _webhook_email_tags_module.EMAIL_TOKEN_MAX_PER_HOUR
_init_email = _webhook_email_tags_module._init_email
WEBHOOK_LOG_MAX_AGE_DAYS = _webhook_email_tags_module.WEBHOOK_LOG_MAX_AGE_DAYS
WEBHOOK_COUNTER_RETENTION_DAYS = _webhook_email_tags_module.WEBHOOK_COUNTER_RETENTION_DAYS
WEBHOOK_ATTEMPTED_FAILED = _webhook_email_tags_module.WEBHOOK_ATTEMPTED_FAILED
WEBHOOK_PROBE_DELIVERED = _webhook_email_tags_module.WEBHOOK_PROBE_DELIVERED
WEBHOOK_PROBE_FAILED = _webhook_email_tags_module.WEBHOOK_PROBE_FAILED
WEBHOOK_DROP_REASONS = _webhook_email_tags_module.WEBHOOK_DROP_REASONS
_counter_cutoff_day = _webhook_email_tags_module._counter_cutoff_day
_init_webhook_log = _webhook_email_tags_module._init_webhook_log
_init_user_timezone = _webhook_email_tags_module._init_user_timezone
valid_timezone_name = _webhook_email_tags_module.valid_timezone_name
set_user_timezone = _webhook_email_tags_module.set_user_timezone
format_timestamp_in_timezone = _webhook_email_tags_module.format_timestamp_in_timezone
_counter_kinds = _webhook_email_tags_module._counter_kinds
record_webhook_delivery = _webhook_email_tags_module.record_webhook_delivery
list_webhook_deliveries = _webhook_email_tags_module.list_webhook_deliveries
webhook_delivery_summary = _webhook_email_tags_module.webhook_delivery_summary
webhook_dropped_counts = _webhook_email_tags_module.webhook_dropped_counts
get_user_by_email = _webhook_email_tags_module.get_user_by_email
set_user_email = _webhook_email_tags_module.set_user_email
create_email_token = _webhook_email_tags_module.create_email_token
peek_email_token = _webhook_email_tags_module.peek_email_token
consume_email_token = _webhook_email_tags_module.consume_email_token
invalidate_email_tokens = _webhook_email_tags_module.invalidate_email_tokens
mark_email_verified = _webhook_email_tags_module.mark_email_verified
claim_alert_email = _webhook_email_tags_module.claim_alert_email
release_alert_email = _webhook_email_tags_module.release_alert_email
get_alert_email_target = _webhook_email_tags_module.get_alert_email_target
MAX_TAGS_PER_DATASET = _webhook_email_tags_module.MAX_TAGS_PER_DATASET
MAX_TAG_LENGTH = _webhook_email_tags_module.MAX_TAG_LENGTH
_init_tags = _webhook_email_tags_module._init_tags
normalize_tag = _webhook_email_tags_module.normalize_tag
list_dataset_tags = _webhook_email_tags_module.list_dataset_tags
add_dataset_tags = _webhook_email_tags_module.add_dataset_tags
remove_dataset_tag = _webhook_email_tags_module.remove_dataset_tag

# Track FM store split: api keys and share links live in a leaf module;
# re-exported here so every existing caller is unchanged. Patch
# keys_share for internal calls.
import keys_share as _keys_share_module

create_api_key = _keys_share_module.create_api_key
list_api_keys = _keys_share_module.list_api_keys
revoke_api_key = _keys_share_module.revoke_api_key
authenticate_api_key = _keys_share_module.authenticate_api_key
touch_api_key = _keys_share_module.touch_api_key
create_share_link = _keys_share_module.create_share_link
list_share_links = _keys_share_module.list_share_links
revoke_share_link = _keys_share_module.revoke_share_link
get_active_share_link = _keys_share_module.get_active_share_link
record_share_open = _keys_share_module.record_share_open

# Track FO store split: users, settings, and ingest replay live in a
# leaf module; re-exported here so every existing caller is
# unchanged. Patch users_settings for internal calls.
import users_settings as _users_settings_module

normalize_identity = _users_settings_module.normalize_identity
create_user = _users_settings_module.create_user
get_user = _users_settings_module.get_user
get_user_by_id = _users_settings_module.get_user_by_id
set_retention = _users_settings_module.set_retention
update_password_hash = _users_settings_module.update_password_hash
change_password = _users_settings_module.change_password
get_personal_workspace = _users_settings_module.get_personal_workspace
SETTINGS_FIELDS = _users_settings_module.SETTINGS_FIELDS
get_dataset_settings = _users_settings_module.get_dataset_settings
upsert_dataset_settings = _users_settings_module.upsert_dataset_settings
list_freshness_settings = _users_settings_module.list_freshness_settings
usage_counts = _users_settings_module.usage_counts
get_ingest_replay = _users_settings_module.get_ingest_replay
save_ingest_replay = _users_settings_module.save_ingest_replay
source_url_host = _users_settings_module.source_url_host
bound_source_header = _users_settings_module.bound_source_header

_connect = dbconn.connect

# Track FQ store split: database initialization and migrations
# live in a leaf module; re-exported here so every existing
# caller is unchanged. Patch store_init for internal calls.
import store_init as _store_init_module

init_db = _store_init_module.init_db
log = _store_init_module.log
_migrate_trust = _store_init_module._migrate_trust
_normalize_existing_usernames = (
    _store_init_module._normalize_existing_usernames
)
_add_column_if_missing = _store_init_module._add_column_if_missing
_init_recurring = _store_init_module._init_recurring
SOURCE_HEADER_NAMES = _store_init_module.SOURCE_HEADER_NAMES
SOURCE_HEADER_VALUE_MAX = _store_init_module.SOURCE_HEADER_VALUE_MAX
_init_fetch_auth = _store_init_module._init_fetch_auth


# ---- contract versions, clone, delete, retention, account (T2) ---------------


def audit_security_event(db_path, actor_user_id, event_type, surface):
    """Audit a refused or injection-shaped attempt (track EB).

    Surface name only: never the payload, object id, path, or any
    secret, so the record cannot confirm what exists or leak what
    was sent. Repeats inside 15 minutes aggregate into a count on
    the one entry, so enumeration after a first probe stays
    visible without flooding the log. A global hourly cap bounds
    Sybil-account flooding.
    """
    if not actor_user_id:
        return
    surface = "".join(
        c for c in str(surface) if c.isalnum() or c in "._-")[:80]
    if not surface:
        return
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        recent = conn.execute(
            "SELECT id, metadata_json FROM audit_log "
            "WHERE actor_user_id = ? AND event_type = ? "
            "AND created_at >= datetime('now', '-15 minutes') "
            "ORDER BY id DESC LIMIT 20",
            (actor_user_id, event_type),
        ).fetchall()
        for row in recent:
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except ValueError:
                continue
            if meta.get("surface") == surface:
                meta["count"] = int(meta.get("count", 1)) + 1
                conn.execute(
                    "UPDATE audit_log SET metadata_json = ? "
                    "WHERE id = ?",
                    (json.dumps(meta, sort_keys=True), row["id"]))
                return
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM audit_log "
            "WHERE event_type IN ('refused_object_access', "
            "'injection_shaped_input') "
            "AND created_at >= datetime('now', '-1 hour')"
        ).fetchone()["n"]
        if total >= 1000:
            return
        _audit(conn, event_type,
               "Security attempt refused or flagged",
               actor_user_id=actor_user_id, surface=surface, count=1)


def list_audit_log(db_path, actor_user_id=None, dataset_id=None, event_type=None):
    """Audit rows, oldest first, optionally filtered. Not exposed in the UI."""
    clauses, params = [], []
    for column, value in (
        ("actor_user_id", actor_user_id),
        ("dataset_id", dataset_id),
        ("event_type", event_type),
    ):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM audit_log{where} ORDER BY id", params
        ).fetchall()
    result = []
    for row in rows:
        entry = dict(row)
        entry["metadata"] = json.loads(entry.pop("metadata_json"))
        result.append(entry)
    return result


def get_run_source_text(db_path, run_id):
    """The original CSV text of a run, or None (older runs did not keep it).
    Separate from get_run so normal pages never load up to 5 MB."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT source_csv_text FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        return row["source_csv_text"] if row else None


def run_has_source_text(db_path, run_id) -> bool:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT source_csv_text IS NOT NULL AS has FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        return bool(row and row["has"])


def previous_run(db_path, dataset_id, run_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, total_rows, created_at FROM runs"
            " WHERE dataset_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (dataset_id, run_id),
        ).fetchone()
        return dict(row) if row else None


def previous_delivery(db_path, dataset_id):
    """Latest delivery run (manual, API, or URL fetch) of a dataset.

    Scheduled re-checks are not deliveries and never count here, so a
    re-check of the stored file cannot mask or manufacture a duplicate.
    Returns {id, content_hash, created_at} or None; legacy runs carry
    a NULL hash and can never match.
    """
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, content_hash, created_at FROM runs"
            " WHERE dataset_id = ? AND source IN ('manual', 'api', 'url')"
            " ORDER BY id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        return dict(row) if row else None


def _run_summary(conn, row):
    """Exact run aggregates for diffs, without loading the violation list.
    Legacy runs without metadata aggregate in SQLite, like get_run."""
    summary = dict(row)
    metadata = summary.pop("violation_metadata_json")
    if metadata:
        parsed = json.loads(metadata)
        summary["violations_total"] = parsed["violations_total"]
        summary["violations_summary"] = parsed.get("violations_summary", [])
        detail = parsed.get("acknowledgement_excess_detail", [])
        precedence, guards = engine.guard_reason_totals(detail)
        summary["acknowledgement_excess_reasons"] = parsed.get(
            "acknowledgement_excess_reasons", precedence
        )
        summary["acknowledgement_guard_reasons"] = parsed.get(
            "acknowledgement_guard_reasons", guards
        )
    else:
        summary["violations_total"] = conn.execute(
            "SELECT COUNT(*) FROM violations WHERE run_id = ?", (summary["id"],)
        ).fetchone()[0]
        grouped = conn.execute(
            """
            SELECT column_name AS column, rule, severity, acknowledged,
                   COUNT(*) AS count
            FROM violations WHERE run_id = ?
            GROUP BY column_name, rule, severity, acknowledged
            ORDER BY count DESC, column_name, rule, severity
            """,
            (summary["id"],),
        ).fetchall()
        summary["violations_summary"] = [
            {
                **{k: g[k] for k in ("column", "rule", "severity", "count")},
                **({"acknowledged": True} if g["acknowledged"] else {}),
            }
            for g in grouped
        ]
    return summary


_SUMMARY_COLUMNS = (
    "r.id, r.dataset_id, r.filename, r.score, r.errors, r.warnings,"
    " r.acknowledged_warnings, r.acknowledgement_excess_warnings,"
    " r.acknowledgement_aggregate_excess_warnings,"
    " r.acknowledgement_deviation_excess_warnings,"
    " r.acknowledgement_aggregate_deviation_excess_warnings,"
    " r.total_rows, r.checks_run, r.source, r.created_at,"
    " r.contract_version_id, r.violation_metadata_json, r.duplicate_of_run_id,"
    " v.version_no AS contract_version_no"
)
_SUMMARY_FROM = (
    " FROM runs r"
    " LEFT JOIN contract_versions v ON v.id = r.contract_version_id"
)


def previous_run_summary(db_path, dataset_id, run_id):
    """Aggregates of the previous completed run of the dataset, or None.
    Every saved run is completed; rejected files never create one."""
    with _connect(db_path) as conn:
        row = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS}{_SUMMARY_FROM}"
            " WHERE r.dataset_id = ? AND r.id < ? ORDER BY r.id DESC LIMIT 1",
            (dataset_id, run_id),
        ).fetchone()
        return _run_summary(conn, row) if row else None


def run_summaries(db_path, dataset_id, limit=20):
    """Newest run aggregates first, for the runs API diff chain."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT {_SUMMARY_COLUMNS}{_SUMMARY_FROM}"
            " WHERE r.dataset_id = ? ORDER BY r.id DESC LIMIT ?",
            (dataset_id, limit),
        ).fetchall()
        return [_run_summary(conn, row) for row in rows]


def prune_runs(db_path, dataset_id, now=None) -> int:
    """Delete runs beyond the dataset's retention rule, with their violations,
    alerts, and share links. Newest runs (created_at, then id) are kept.
    Returns the count."""
    from datetime import timedelta

    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT workspace_id, retention_max_runs, retention_days"
            " FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if row is None:
            return 0
        if row["retention_max_runs"] is not None:
            ids = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT -1 OFFSET ?",
                (dataset_id, row["retention_max_runs"]),
            ).fetchall()
        elif row["retention_days"] is not None:
            now_dt = datetime.fromisoformat(now) if now else timeutil.utc_now()
            cutoff = (now_dt - timedelta(days=row["retention_days"])).isoformat()
            ids = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ? AND created_at < ?",
                (dataset_id, cutoff),
            ).fetchall()
        else:
            return 0
        ids = [r[0] for r in ids]
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            for table, column in (
                ("violations", "run_id"),
                ("alerts", "run_id"),
                ("share_links", "run_id"),
                ("runs", "id"),
            ):
                conn.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})", chunk)
        if ids:
            _audit(
                conn,
                "retention_pruned",
                f"{len(ids)} runs removed by retention",
                None,
                row["workspace_id"],
                dataset_id,
                runs_deleted=len(ids),
            )
        return len(ids)


def list_retention_dataset_ids(db_path):
    with _connect(db_path) as conn:
        return [
            r[0]
            for r in conn.execute(
                "SELECT id FROM datasets WHERE retention_max_runs IS NOT NULL"
                " OR retention_days IS NOT NULL ORDER BY id"
            )
        ]


def latest_delivery_run(db_path, dataset_id, after_iso, through_iso):
    """Newest real delivery (manual, API, or URL fetch with rows) in the deadline window.
    Scheduled re-checks of a stored file are not deliveries."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, source, total_rows, created_at FROM runs
            WHERE dataset_id = ? AND source IN ('manual', 'api', 'url')
              AND total_rows > 0 AND created_at > ? AND created_at <= ?
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (dataset_id, after_iso, through_iso),
        ).fetchone()
        return dict(row) if row else None


def purge_run_sources(db_path, user_id, *, now=None, max_bytes=None):
    if max_bytes is None:
        max_bytes = _datasets_module.MAX_RUN_SOURCE_BYTES_PER_ACCOUNT
    now = now or timeutil.utc_now()
    cutoff = (now - timedelta(days=90)).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE runs SET source_csv_text = NULL"
            " WHERE source_csv_text IS NOT NULL AND created_at < ?",
            (cutoff,),
        )
        conn.execute(
            """
            WITH retained AS (
                SELECT r.id, SUM(LENGTH(CAST(r.source_csv_text AS BLOB))) OVER (
                    ORDER BY r.created_at DESC, r.id DESC ROWS UNBOUNDED PRECEDING
                ) AS retained_bytes
                FROM runs r JOIN datasets d ON r.dataset_id = d.id
                WHERE d.user_id = ? AND r.source_csv_text IS NOT NULL
            )
            UPDATE runs SET source_csv_text = NULL
            WHERE id IN (SELECT id FROM retained WHERE retained_bytes > ?)
            """,
            (user_id, max_bytes),
        )
