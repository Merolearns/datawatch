import json
import logging
import secrets
import sqlite3
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import audit as _audit_module
import dbconn
import engine
import events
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

_connect = dbconn.connect


def init_db(db_path) -> None:
    with _connect(db_path) as conn:
        # WAL lets readers proceed while the scheduler writes, which
        # matters with one gunicorn worker serving pages and running
        # checks against the same file. It is persistent in the database
        # header, so setting it here covers every later connection; the
        # -wal and -shm sidecar files live beside the database in the
        # same volume. If the filesystem cannot do WAL, keep serving in
        # rollback-journal mode and log it rather than failing startup.
        try:
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                log.warning("event=wal_unavailable journal_mode=%s", mode)
            conn.execute("PRAGMA journal_size_limit = 67108864")
        except sqlite3.Error as exc:
            log.warning(
                "event=wal_unavailable error_type=%s", type(exc).__name__
            )
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                contract_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY,
                dataset_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                score REAL NOT NULL,
                errors INTEGER NOT NULL,
                warnings INTEGER NOT NULL,
                total_rows INTEGER NOT NULL,
                checks_run INTEGER NOT NULL,
                column_stats_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS violations (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL,
                row_no INTEGER,
                column_name TEXT,
                rule TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY,
                dataset_id INTEGER UNIQUE NOT NULL,
                interval_minutes INTEGER NOT NULL DEFAULT 60,
                enabled INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                next_run_at TEXT
            );

            CREATE TABLE IF NOT EXISTS alert_rules (
                dataset_id INTEGER PRIMARY KEY,
                score_below REAL,
                errors_above INTEGER
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY,
                dataset_id INTEGER NOT NULL,
                run_id INTEGER,
                rule TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                acknowledged INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS support_messages (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                handled_at TEXT,
                closed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS support_replies (
                id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                author TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                was_final INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS support_notes (
                id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                author TEXT,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                corrects_note_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS support_events (
                id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                actor TEXT,
                detail TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_contracts (
                token TEXT PRIMARY KEY,
                contract_json TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            """
        )
        # Migrate databases created before Phase 2: add the new columns
        # when they are missing. Existing data is left untouched.
        _add_column_if_missing(conn, "runs", "profile_json", "TEXT")
        # Track BG: final-reply close, note authorship.
        _add_column_if_missing(conn, "support_messages", "closed_at", "TEXT")
        _add_column_if_missing(
            conn, "support_replies", "final", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "support_notes", "author", "TEXT")
        # Track BH: correction-note links.
        _add_column_if_missing(
            conn, "support_notes", "corrects_note_id", "INTEGER")
        _add_column_if_missing(
            conn, "support_replies", "was_final",
            "INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS"
            " idx_support_one_final_reply"
            " ON support_replies (message_id) WHERE final = 1"
        )
        # Duplicate-delivery detection and header-alias arrivals.
        # content_hash is the SHA-256 of the normalized delivery (see
        # engine.content_hash); duplicate_of_run_id points at the
        # previous delivery with identical normalized content;
        # column_sources_json records {contract column: header name it
        # arrived under} for alias arrivals only. Legacy runs have
        # NULLs and are never flagged as duplicates.
        _add_column_if_missing(conn, "runs", "content_hash", "TEXT")
        _add_column_if_missing(conn, "runs", "duplicate_of_run_id", "INTEGER")
        _add_column_if_missing(conn, "runs", "column_sources_json", "TEXT")
        # How the delivery arrived (encoding is checker-only; runs
        # record delimiter/format and decimal-comma normalization).
        _add_column_if_missing(conn, "runs", "source_info", "TEXT")
        # Warning-severity alert threshold: NULL means warnings never
        # alert, which is the default for every existing dataset.
        _add_column_if_missing(conn, "alert_rules", "warnings_above", "INTEGER")
        # Acknowledged warnings are excluded from runs.warnings (the
        # count badges, alerts, and digest read) and disclosed in
        # their own column; violations carry the per-row mark.
        _add_column_if_missing(
            conn, "runs", "acknowledged_warnings",
            "INTEGER NOT NULL DEFAULT 0",
        )
        _add_column_if_missing(
            conn, "violations", "acknowledged",
            "INTEGER NOT NULL DEFAULT 0",
        )
        # Grouped-rule violations name their group, so the owner
        # can acknowledge one group's warnings and the dataset
        # page can offer that scope from the latest run.
        _add_column_if_missing(conn, "violations", "group_value", "TEXT")
        _add_column_if_missing(conn, "violations", "group_by", "TEXT")
        # Rule-instance identity for cross-field violations, so an
        # acknowledgement binds to the exact rule that fired.
        _add_column_if_missing(
            conn, "violations", "rule_fingerprint", "TEXT"
        )
        # Warnings that matched an acknowledgement group but grew
        # past its ceiling: counted in runs.warnings, disclosed in
        # their own column so the growth is visible in the digest.
        _add_column_if_missing(
            conn, "runs", "acknowledgement_excess_warnings",
            "INTEGER NOT NULL DEFAULT 0",
        )
        # Subsets of the excess by guard: held back by the dataset
        # aggregate acknowledgement cap, or by a numeric
        # aggregate deviation bound. Disclosed separately so the
        # owner can tell which guard fired.
        _add_column_if_missing(
            conn, "runs",
            "acknowledgement_aggregate_excess_warnings",
            "INTEGER NOT NULL DEFAULT 0",
        )
        _add_column_if_missing(
            conn, "runs",
            "acknowledgement_deviation_excess_warnings",
            "INTEGER NOT NULL DEFAULT 0",
        )
        # Numeric aggregate failures record how far the total sat
        # from expected, so acknowledging one records the
        # deviation the owner accepted.
        _add_column_if_missing(conn, "violations", "deviation", "TEXT")
        # The expected total a numeric aggregate deviation is
        # measured from, so a materiality bound (a percentage of
        # expected) can be recorded and judged at any scale.
        _add_column_if_missing(conn, "violations", "expected", "TEXT")
        # Owner-set dataset cap on total acknowledged warnings
        # per delivery; NULL derives a default from the active
        # acknowledgements (see ack_aggregate_cap_for).
        _add_column_if_missing(
            conn, "datasets", "ack_aggregate_cap", "INTEGER"
        )
        # Owner-set dataset cap on total acknowledged absolute
        # deviation per delivery, exact decimal text; NULL
        # derives a default (see
        # ack_aggregate_deviation_cap_for).
        _add_column_if_missing(
            conn, "datasets", "ack_aggregate_deviation_cap", "TEXT"
        )
        _add_column_if_missing(
            conn, "runs",
            "acknowledgement_aggregate_deviation_excess_warnings",
            "INTEGER NOT NULL DEFAULT 0",
        )
        # Archived datasets keep their data but stop scheduling,
        # freshness and acknowledgement lifecycle alerts, and
        # review deadlines, until the owner unarchives them.
        _add_column_if_missing(conn, "datasets", "archived_at", "TEXT")
        _init_warning_acknowledgements(conn)
        _init_group_rename_lifecycle(conn)
        _add_column_if_missing(conn, "runs", "source", "TEXT NOT NULL DEFAULT 'manual'")
        _add_column_if_missing(conn, "datasets", "last_csv_text", "TEXT")
        _add_column_if_missing(conn, "datasets", "last_filename", "TEXT")
        _add_column_if_missing(
            conn, "datasets", "pattern_blocked", "INTEGER NOT NULL DEFAULT 0"
        )
        _normalize_existing_usernames(conn)
        _migrate_trust(conn)
        _init_recurring(conn)
        _init_email(conn)
        _init_fetch_auth(conn)
        _init_webhook_log(conn)
        _init_user_timezone(conn)
        _init_tags(conn)
        events.init_schema(conn)


log = logging.getLogger(__name__)


def _migrate_trust(conn) -> None:
    """Workspaces, contract versions, audit log, retention. Idempotent.

    Multi-tenant readiness: every user owns one personal workspace and
    every dataset belongs to a workspace. Authorization is still checked
    against datasets.user_id (owner only); membership rows record the
    owner role and nothing reads them for access decisions yet.
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS workspaces (
            id INTEGER PRIMARY KEY,
            owner_user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS workspace_members (
            workspace_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (workspace_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS contract_versions (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            version_no INTEGER NOT NULL,
            contract_json TEXT NOT NULL,
            created_by_user_id INTEGER,
            change_summary TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (dataset_id, version_no)
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY,
            actor_user_id INTEGER,
            workspace_id INTEGER,
            dataset_id INTEGER,
            event_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    _add_column_if_missing(
        conn, "users", "session_version", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(conn, "users", "session_epoch", "TEXT NOT NULL DEFAULT ''")
    conn.execute(
        "UPDATE users SET session_epoch = lower(hex(randomblob(32)))"
        " WHERE session_epoch = ''"
    )
    user_cols = [
        row["name"] for row in conn.execute("PRAGMA table_info(users)")
    ]
    if "guard_notice_pending" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN guard_notice_pending"
            " INTEGER NOT NULL DEFAULT 0"
        )
        conn.execute(
            "ALTER TABLE users ADD COLUMN"
            " guard_notice_dismissed_at TEXT"
        )
        # Existing owners only: accounts that already had a
        # dataset when this column arrived saw guard and digest
        # numbers change under them, so they get the one-time
        # notice. New accounts never do.
        conn.execute(
            "UPDATE users SET guard_notice_pending = 1"
            " WHERE id IN (SELECT user_id FROM datasets)"
        )
    for column in (
        "workspace_id",
        "current_contract_version_id",
        "retention_max_runs",
        "retention_days",
    ):
        _add_column_if_missing(conn, "datasets", column, "INTEGER")
    _add_column_if_missing(conn, "runs", "contract_version_id", "INTEGER")
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_contract_versions_dataset
            ON contract_versions (dataset_id, version_no);
        CREATE INDEX IF NOT EXISTS idx_runs_dataset_created
            ON runs (dataset_id, created_at, id);
        CREATE INDEX IF NOT EXISTS idx_audit_actor
            ON audit_log (actor_user_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_dataset
            ON audit_log (dataset_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_datasets_user ON datasets (user_id);
        CREATE INDEX IF NOT EXISTS idx_datasets_workspace ON datasets (workspace_id);
        CREATE INDEX IF NOT EXISTS idx_violations_run ON violations (run_id);
        CREATE INDEX IF NOT EXISTS idx_alerts_dataset_created
            ON alerts (dataset_id, created_at, id);
        CREATE INDEX IF NOT EXISTS idx_schedules_due
            ON schedules (enabled, next_run_at, id);
        """
    )
    # Backfill legacy rows. Each step only touches rows still missing data,
    # so repeated init_db calls add nothing.
    for (user_id,) in conn.execute(
        "SELECT id FROM users WHERE id NOT IN (SELECT owner_user_id FROM workspaces)"
    ).fetchall():
        _personal_workspace_id(conn, user_id)
    for row in conn.execute(
        "SELECT id, user_id FROM datasets WHERE workspace_id IS NULL"
    ).fetchall():
        conn.execute(
            "UPDATE datasets SET workspace_id = ? WHERE id = ?",
            (_personal_workspace_id(conn, row["user_id"]), row["id"]),
        )
    now = _utc_now()
    conn.execute(
        """
        INSERT INTO contract_versions
            (dataset_id, version_no, contract_json, created_by_user_id,
             change_summary, created_at)
        SELECT d.id, 1, d.contract_json, d.user_id, 'Initial version', ?
        FROM datasets d
        WHERE NOT EXISTS (SELECT 1 FROM contract_versions v WHERE v.dataset_id = d.id)
        """,
        (now,),
    )
    conn.execute(
        """
        UPDATE datasets SET current_contract_version_id = (
            SELECT v.id FROM contract_versions v WHERE v.dataset_id = datasets.id
            ORDER BY v.version_no DESC LIMIT 1
        ) WHERE current_contract_version_id IS NULL
        """
    )
    conn.execute(
        """
        UPDATE runs SET contract_version_id = (
            SELECT v.id FROM contract_versions v
            WHERE v.dataset_id = runs.dataset_id AND v.version_no = 1
        ) WHERE contract_version_id IS NULL
        """
    )


def normalize_identity(value: str) -> str:
    """Canonical form for a username used as an identity key (gate #20).

    NFKC folds compatibility variants (fullwidth, ligatures, modifier
    capitals such as 'ᴮᴵᴳᴮᴵᴿᴰ') to their plain form; casefold folds case.
    Stored usernames are always in this form, so the UNIQUE constraint on
    users.username enforces uniqueness on the normalized form. Idempotent:
    normalizing an already-normalized value is a no-op.
    """
    return unicodedata.normalize("NFKC", (value or "").strip()).casefold()


def _normalize_existing_usernames(conn) -> dict:
    """One-time backfill: rewrite stored usernames to normalized form.

    Runs inside init_db, so every app start converges legacy rows. Idempotent
    (already-normalized rows are untouched). On collision, two accounts
    normalize to the same name: the earliest-created account keeps the name
    and later ones are renamed to '<name>~<id>' (unique by id) and logged,
    so no account is silently merged or locked out. Returns a report dict.
    """
    rows = conn.execute("SELECT id, username FROM users ORDER BY id").fetchall()
    raw_names = {row["username"] for row in rows}
    owner: dict[str, int] = {}
    renamed = []
    normalized = 0
    for row in rows:
        norm = normalize_identity(row["username"])
        if norm in owner:
            # Collision: an earlier account already owns this name.
            new_name = f"{norm}~{row['id']}"
            while new_name in owner or new_name in raw_names:
                new_name = f"{new_name}~{row['id']}"
            conn.execute(
                "UPDATE users SET username = ? WHERE id = ?", (new_name, row["id"])
            )
            owner[new_name] = row["id"]
            renamed.append((row["id"], row["username"], new_name))
            log.warning(
                "username normalization collision: user %s %r renamed to %r",
                row["id"],
                row["username"],
                new_name,
            )
        else:
            owner[norm] = row["id"]
            if row["username"] != norm:
                conn.execute(
                    "UPDATE users SET username = ? WHERE id = ?", (norm, row["id"])
                )
                normalized += 1
    return {"normalized": normalized, "renamed": renamed}


_add_column_if_missing = dbconn.add_column_if_missing


def create_user(db_path, username, password_hash, email=None) -> int:
    """Gate #20: the username is stored in normalized form (NFKC + casefold),
    so a confusable variant of an existing username collides here and is
    rejected as taken instead of becoming a second account. Email is
    optional and stored unverified; one address maps to one account so a
    password-reset request can never be ambiguous."""
    username = normalize_identity(username)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if email and conn.execute(
            "SELECT 1 FROM users WHERE email = ?", (email,)
        ).fetchone():
            raise ValueError("email already in use")
        try:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, created_at, session_epoch, email)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, password_hash, _utc_now(), secrets.token_hex(32), email),
            )
        except sqlite3.IntegrityError:
            raise ValueError("username taken")
        _personal_workspace_id(conn, cur.lastrowid)
        return cur.lastrowid


def get_user(db_path, username):
    username = normalize_identity(username)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version, session_epoch, measurement_source, is_admin, email, email_verified_at, timezone"
            " FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        return dict(row) if row else None


def get_user_by_id(db_path, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version, session_epoch, measurement_source, is_admin, email, email_verified_at, timezone"
            " FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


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


def set_retention(db_path, dataset_id, user_id, max_runs=None, days=None) -> bool:
    """Store at most one of max_runs / days (both None keeps every run)."""
    if max_runs is not None and days is not None:
        raise ValueError("choose one retention rule")
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE datasets SET retention_max_runs = ?, retention_days = ?"
            " WHERE id = ? AND user_id = ?",
            (max_runs, days, dataset_id, user_id),
        )
        return cur.rowcount > 0


# --- Recurring value: API keys, share links, dataset settings (T3) ---


def _init_recurring(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ingest_idempotency (
            user_id INTEGER NOT NULL,
            dataset_id INTEGER NOT NULL,
            request_key TEXT NOT NULL,
            run_id INTEGER NOT NULL,
            response_json TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            PRIMARY KEY (user_id, dataset_id, request_key)
        );

        CREATE INDEX IF NOT EXISTS ingest_idempotency_expiry
            ON ingest_idempotency(expires_at);

        CREATE TABLE IF NOT EXISTS builder_create_tokens (
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL,
            dataset_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            fingerprint TEXT,
            kind TEXT,
            source_id INTEGER,
            result_name TEXT,
            PRIMARY KEY (user_id, token_hash)
        );

        CREATE TABLE IF NOT EXISTS create_token_invalid_attempts (
            user_id INTEGER NOT NULL,
            attempted_at REAL NOT NULL
        );

        CREATE INDEX IF NOT EXISTS create_token_invalid_attempts_user
            ON create_token_invalid_attempts(user_id, attempted_at);

        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            key_hash TEXT UNIQUE NOT NULL,
            key_prefix TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            revoked_at TEXT
        );

        CREATE TABLE IF NOT EXISTS share_links (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            last_opened_at TEXT,
            open_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS webhook_signing_secrets (
            dataset_id INTEGER PRIMARY KEY,
            secret_enc TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            previous_secret_enc TEXT,
            previous_fingerprint TEXT,
            overlap_until TEXT
        );

        CREATE TABLE IF NOT EXISTS signing_overlap_purge_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            last_run_at TEXT,
            last_count INTEGER NOT NULL DEFAULT 0,
            run_started_at TEXT,
            run_batches INTEGER NOT NULL DEFAULT 0,
            run_purged INTEGER NOT NULL DEFAULT 0,
            run_retries INTEGER NOT NULL DEFAULT 0,
            run_token TEXT,
            run_progress_at TEXT,
            run_reset_date TEXT,
            last_interrupted_at TEXT,
            last_interrupted_purged INTEGER
        );

        CREATE TABLE IF NOT EXISTS dataset_settings (
            dataset_id INTEGER PRIMARY KEY,
            source_url TEXT,
            webhook_url TEXT,
            freshness_time TEXT,
            freshness_utc_offset_minutes INTEGER,
            row_count_change_pct REAL,
            updated_at TEXT NOT NULL
        );
        """
    )
    # Owner-stated delivery cadence in days; the fallback when
    # delivery history is too thin to measure an interval for
    # acknowledgement review windows.
    _add_column_if_missing(
        conn, "dataset_settings", "expected_interval_days", "INTEGER"
    )
    # Track DC: rotation overlap keeps the previous
    # secret, encrypted the same way, until a stated
    # expiry so receivers can switch without a gap.
    for _col in ("previous_secret_enc",
                 "previous_fingerprint", "overlap_until"):
        _add_column_if_missing(
            conn, "webhook_signing_secrets", _col, "TEXT")
    _add_column_if_missing(conn, "alerts", "dedupe_key", "TEXT")
    _add_column_if_missing(conn, "runs", "source_csv_text", "TEXT")
    _add_column_if_missing(conn, "runs", "violation_metadata_json", "TEXT")
    _add_column_if_missing(conn, "ingest_idempotency", "payload_hash", "TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS alerts_dedupe_key"
        " ON alerts(dedupe_key) WHERE dedupe_key IS NOT NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS share_links_run_id ON share_links(run_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_api_keys_user"
        " ON api_keys (user_id, revoked_at)"
    )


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


def create_api_key(db_path, user_id, name, raw_key, max_active=10):
    """Store only the key's hash. Returns the id, or None at the active cap."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND revoked_at IS NULL",
            (user_id,),
        ).fetchone()[0]
        if active >= max_active:
            return None
        cur = conn.execute(
            "INSERT INTO api_keys (user_id, name, key_hash, key_prefix, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, name, _token_key(raw_key), raw_key[:12], _utc_now()),
        )
        return cur.lastrowid


def list_api_keys(db_path, user_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, name, key_prefix, created_at, last_used_at, revoked_at"
            " FROM api_keys WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def revoke_api_key(db_path, key_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE api_keys SET revoked_at = COALESCE(revoked_at, ?)"
            " WHERE id = ? AND user_id = ?",
            (_utc_now(), key_id, user_id),
        )
        return cur.rowcount > 0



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


def update_password_hash(db_path, user_id, new_hash) -> None:
    """Replace the stored hash without touching sessions. Used for
    transparent rehash-on-login when the PBKDF2 iteration count has
    been raised since the hash was made."""
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (new_hash, user_id),
        )


def change_password(db_path, user_id, new_hash) -> int:
    """Store the new hash and bump session_version so every other session
    is rejected. Returns the new session_version."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1"
            " WHERE id = ? RETURNING session_version",
            (new_hash, user_id),
        ).fetchone()
        _audit(conn, "account_password_changed", "Password changed", user_id)
        return row[0]


def get_personal_workspace(db_path, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, name, created_at FROM workspaces WHERE owner_user_id = ?"
            " ORDER BY id LIMIT 1",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def authenticate_api_key(db_path, raw_key):
    """Returns {id, user_id} for a live key, else None. Revoked never match."""
    if not raw_key:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, user_id FROM api_keys"
            " WHERE key_hash = ? AND revoked_at IS NULL",
            (_token_key(raw_key),),
        ).fetchone()
        return dict(row) if row else None


def touch_api_key(db_path, key_id):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE api_keys SET last_used_at = ? WHERE id = ?", (_utc_now(), key_id)
        )


def create_share_link(db_path, run_id, raw_token, expires_at) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO share_links (run_id, token_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (run_id, _token_key(raw_token), _utc_now(), expires_at),
        )
        with events.isolated(conn):
            row = conn.execute(
                "SELECT r.dataset_id, d.contract_json FROM runs r"
                " JOIN datasets d ON d.id = r.dataset_id WHERE r.id=?",
                (run_id,),
            ).fetchone()
            if row and not _is_sample_contract_json(row["contract_json"]):
                days = round(
                    (
                        datetime.fromisoformat(expires_at)
                        - datetime.fromisoformat(_utc_now())
                    ).total_seconds()
                    / 86400
                )
                events.record(
                    conn,
                    "share_link_created",
                    {"expiry_days": str(days) if days in (1, 7, 30, 90) else "other"},
                    dataset_id=row[0],
                )
        return cur.lastrowid


def list_share_links(db_path, run_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, run_id, created_at, expires_at, revoked_at, last_opened_at,"
            " open_count FROM share_links WHERE run_id = ? ORDER BY id DESC",
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def revoke_share_link(db_path, link_id, run_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE share_links SET revoked_at = COALESCE(revoked_at, ?)
            WHERE id = ? AND run_id = ? AND run_id IN (
                SELECT r.id FROM runs r JOIN datasets d ON d.id = r.dataset_id
                WHERE d.user_id = ?
            )
            """,
            (_utc_now(), link_id, run_id, user_id),
        )
        return cur.rowcount > 0


def get_active_share_link(db_path, raw_token, now_iso=None):
    """The link for a token if it is neither revoked nor expired, else None."""
    if not raw_token:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, run_id, expires_at FROM share_links"
            " WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?",
            (_token_key(raw_token), now_iso or _utc_now()),
        ).fetchone()
        return dict(row) if row else None


def record_share_open(db_path, link_id):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT s.open_count,r.dataset_id,d.user_id,d.contract_json"
            " FROM share_links s JOIN runs r ON r.id=s.run_id"
            " JOIN datasets d ON d.id=r.dataset_id"
            " WHERE s.id=? AND s.revoked_at IS NULL AND s.expires_at>?",
            (link_id, _utc_now()),
        ).fetchone()
        if row is None:
            return
        viewer = events.context.get().get("viewer_user_id")
        if not _is_sample_contract_json(row["contract_json"]):
            with events.isolated(conn):
                events.record(
                    conn,
                    "share_link_opened",
                    {
                        "open_kind": "first" if row["open_count"] == 0 else "repeat",
                        "viewer_kind": "owner"
                        if viewer == row["user_id"]
                        else "non_owner",
                    },
                    dataset_id=row["dataset_id"],
                )
        conn.execute(
            "UPDATE share_links SET open_count = open_count + 1, last_opened_at = ?"
            " WHERE id = ?",
            (_utc_now(), link_id),
        )


SETTINGS_FIELDS = (
    "source_url",
    "source_header_name",
    "source_header_value",
    "source_header_host",
    "webhook_url",
    "freshness_time",
    "freshness_utc_offset_minutes",
    "row_count_change_pct",
    "email_alerts",
    "expected_interval_days",
)


def get_dataset_settings(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM dataset_settings WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
    result = {field: None for field in SETTINGS_FIELDS}
    result["email_alerts"] = 0
    if row:
        result.update({field: row[field] for field in SETTINGS_FIELDS})
    result["email_alerts"] = 1 if result["email_alerts"] else 0
    return result


def upsert_dataset_settings(db_path, dataset_id, settings):
    values = [settings.get(field) for field in SETTINGS_FIELDS]
    # Partial settings dicts are valid callers; email_alerts is NOT NULL.
    values[SETTINGS_FIELDS.index("email_alerts")] = (
        1 if settings.get("email_alerts") else 0
    )
    with _connect(db_path) as conn:
        conn.execute(
            f"""
            INSERT INTO dataset_settings (dataset_id, {", ".join(SETTINGS_FIELDS)}, updated_at)
            VALUES (?, {", ".join("?" for _ in SETTINGS_FIELDS)}, ?)
            ON CONFLICT(dataset_id) DO UPDATE SET
                {", ".join(f"{f} = excluded.{f}" for f in SETTINGS_FIELDS)},
                updated_at = excluded.updated_at
            """,
            (dataset_id, *values, _utc_now()),
        )


def list_freshness_settings(db_path):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.dataset_id, s.freshness_time, s.freshness_utc_offset_minutes,
                   d.name, d.created_at
            FROM dataset_settings s JOIN datasets d ON d.id = s.dataset_id
            WHERE s.freshness_time IS NOT NULL
              AND d.archived_at IS NULL
            """
        ).fetchall()
        return [dict(row) for row in rows]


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


def usage_counts(db_path, user_id, now=None):
    now = now or timeutil.utc_now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with _connect(db_path) as conn:

        def count(sql, *params):
            return conn.execute(sql, (user_id, *params)).fetchone()[0]

        return {
            "datasets": count("SELECT COUNT(*) FROM datasets WHERE user_id = ?"),
            "recurring_contracts": count(
                "SELECT COUNT(*) FROM datasets d JOIN schedules s"
                " ON s.dataset_id = d.id WHERE d.user_id = ? AND s.enabled = 1"
            ),
            "runs_this_month": count(
                "SELECT COUNT(*) FROM runs r JOIN datasets d ON d.id = r.dataset_id"
                " WHERE d.user_id = ? AND r.created_at >= ?",
                month_start.isoformat(),
            ),
            "active_api_keys": count(
                "SELECT COUNT(*) FROM api_keys WHERE user_id = ? AND revoked_at IS NULL"
            ),
            "active_share_links": count(
                "SELECT COUNT(*) FROM share_links l JOIN runs r ON r.id = l.run_id"
                " JOIN datasets d ON d.id = r.dataset_id WHERE d.user_id = ?"
                " AND l.revoked_at IS NULL AND l.expires_at > ?",
                now.isoformat(),
            ),
            "runs_total": _account_run_count(conn, user_id),
            "source_bytes": sum(_source_bytes(conn, user_id)),
            "quota_datasets": _datasets_module.MAX_DATASETS_PER_ACCOUNT,
            "quota_runs": _datasets_module.MAX_RUNS_PER_ACCOUNT,
            "quota_source_bytes": _datasets_module.MAX_SOURCE_BYTES_PER_ACCOUNT,
        }


def get_ingest_replay(db_path, scope):
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM ingest_idempotency WHERE expires_at <= ?", (now,))
        row = conn.execute(
            "SELECT response_json, payload_hash FROM ingest_idempotency"
            " WHERE user_id = ? AND dataset_id = ? AND request_key = ?",
            scope,
        ).fetchone()
    return (row["payload_hash"], json.loads(row["response_json"])) if row else None


def save_ingest_replay(conn, scope, run_id, response, payload_hash):
    expires = (timeutil.utc_now() + timedelta(days=7)).isoformat()
    conn.execute(
        "INSERT INTO ingest_idempotency"
        " (user_id, dataset_id, request_key, run_id, response_json, expires_at, payload_hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*scope, run_id, json.dumps(response), expires, payload_hash),
    )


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





# --- Authenticated source fetch (track G, host binding track R) ---
#
# A dataset may carry one optional request header (Authorization or
# X-API-Key) sent when the source URL is fetched, for source systems
# that need a key. The value is stored server-side like the source URL
# itself: never rendered, never exported, never logged, deleted with
# the dataset. It is not encrypted at rest; the UI and privacy page
# say so plainly.
#
# The header is bound to the source host it was saved with
# (source_header_host). Changing the source URL to a different host
# clears the saved header unless the value is re-entered in the same
# save, and fetch paths re-check the binding, so a key saved for one
# host is never sent to another.

SOURCE_HEADER_NAMES = ("Authorization", "X-API-Key")
SOURCE_HEADER_VALUE_MAX = 4096


def source_url_host(url):
    """Lowercased hostname of a source URL, or None."""
    if not url:
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def bound_source_header(settings):
    """(name, value) to send for settings, or None.

    The header is sent only when it is bound to the host of the
    current source URL. An unbound header (saved before any source
    URL, or left over from a host change) is never sent."""
    name = settings.get("source_header_name")
    value = settings.get("source_header_value")
    bound_host = settings.get("source_header_host")
    if not name or not value or not bound_host:
        return None
    if bound_host != source_url_host(settings.get("source_url")):
        return None
    return (name, value)


def _init_fetch_auth(conn):
    _add_column_if_missing(conn, "dataset_settings", "source_header_name", "TEXT")
    _add_column_if_missing(conn, "dataset_settings", "source_header_value", "TEXT")
    _add_column_if_missing(conn, "dataset_settings", "source_header_host", "TEXT")
    # Migration: headers saved before host binding existed bind to
    # the source host they were saved alongside.
    rows = conn.execute(
        "SELECT dataset_id, source_url FROM dataset_settings"
        " WHERE source_header_value IS NOT NULL"
        " AND source_header_host IS NULL"
    ).fetchall()
    for row in rows:
        host = source_url_host(row["source_url"])
        if host:
            conn.execute(
                "UPDATE dataset_settings SET source_header_host = ?"
                " WHERE dataset_id = ?",
                (host, row["dataset_id"]),
            )
