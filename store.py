import json
import logging
import secrets
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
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


# Per-account aggregate quotas (beta defaults, generous on purpose).
# They block new growth only: existing data over a quota is grandfathered
# and never deleted by quota enforcement. Rationale: 100 datasets covers
# an agency book of clients; 10,000 stored runs is over a year of hourly
# checks on one dataset; retained source text is capped at 250 MB total
# (run sources already purge to 100 MB, leaving 150 MB of last-file
# copies, about 30 maximum-size files) so one account cannot fill the
# shared disk.
MAX_DATASETS_PER_ACCOUNT = 100
MAX_RUNS_PER_ACCOUNT = 10_000
MAX_SOURCE_BYTES_PER_ACCOUNT = 250_000_000
MAX_RUN_SOURCE_BYTES_PER_ACCOUNT = 100_000_000

# Account export caps: newest rows first, with totals and truncation
# markers in the export so a capped export never looks complete.
EXPORT_MAX_DATASETS = 500
EXPORT_MAX_RUNS_PER_DATASET = 1_000
EXPORT_MAX_VERSIONS_PER_DATASET = 200
EXPORT_MAX_MEASUREMENT_EVENTS = 10_000
# Global budgets across datasets, so a grandfathered account with many
# datasets cannot produce an unbounded in-memory export.
EXPORT_MAX_RUNS_TOTAL = 10_000
EXPORT_MAX_VERSIONS_TOTAL = 2_000
EXPORT_MAX_ACKS_PER_DATASET = 100
EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET = 500
EXPORT_MAX_AUDIT_EVENTS = 1_000
EXPORT_MAX_SUPPORT_MESSAGES = 500
EXPORT_MAX_REFILL_SLOTS_PER_DATASET = 500
# Per-list page sizes for the account export. Every capped list can
# be paged with its own page parameter (page 1 is the newest page,
# the historical default) and bounded by an optional date range, so
# a truncated list is retrievable in full across pages instead of
# being a dead end. Ordering is stable (newest first, id tiebreak)
# so pages never overlap or skip rows between downloads.
EXPORT_PAGE_SIZES = {
    "datasets": EXPORT_MAX_DATASETS,
    "contract_versions": EXPORT_MAX_VERSIONS_PER_DATASET,
    "runs": EXPORT_MAX_RUNS_PER_DATASET,
    "webhook_deliveries": 50,
    "warning_acknowledgements": EXPORT_MAX_ACKS_PER_DATASET,
    "acknowledgement_snapshot_history": (
        EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET
    ),
    "acknowledgement_refill_slots": (
        EXPORT_MAX_REFILL_SLOTS_PER_DATASET
    ),
    "measurement_events": EXPORT_MAX_MEASUREMENT_EVENTS,
    "audit_log": EXPORT_MAX_AUDIT_EVENTS,
    "support_messages": EXPORT_MAX_SUPPORT_MESSAGES,
    "support_replies": EXPORT_MAX_SUPPORT_MESSAGES,
}
class QuotaExceeded(ValueError):
    """A per-account aggregate quota blocks new growth. Existing data is
    untouched; the message tells the user how to get back under quota."""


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


def _personal_workspace_id(conn, user_id) -> int:
    """The user's personal workspace, created with owner membership if missing."""
    row = conn.execute(
        "SELECT id FROM workspaces WHERE owner_user_id = ? ORDER BY id LIMIT 1",
        (user_id,),
    ).fetchone()
    if row:
        return row[0]
    now = _utc_now()
    workspace_id = conn.execute(
        "INSERT INTO workspaces (owner_user_id, name, created_at) VALUES (?, 'Personal', ?)",
        (user_id, now),
    ).lastrowid
    conn.execute(
        "INSERT OR IGNORE INTO workspace_members (workspace_id, user_id, role, created_at)"
        " VALUES (?, ?, 'owner', ?)",
        (workspace_id, user_id, now),
    )
    return workspace_id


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


def _check_dataset_quota(conn, user_id) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM datasets WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    if count >= MAX_DATASETS_PER_ACCOUNT:
        raise QuotaExceeded(
            f"Dataset limit reached ({MAX_DATASETS_PER_ACCOUNT} per account "
            "during beta). Delete a dataset you no longer need, then try again."
        )


def _account_run_count(conn, user_id) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM runs r JOIN datasets d ON d.id = r.dataset_id"
        " WHERE d.user_id = ?",
        (user_id,),
    ).fetchone()[0]


def _check_run_quota(conn, user_id) -> None:
    if _account_run_count(conn, user_id) >= MAX_RUNS_PER_ACCOUNT:
        raise QuotaExceeded(
            f"Stored run limit reached ({MAX_RUNS_PER_ACCOUNT:,} runs per "
            "account during beta). Set a retention rule on a dataset or "
            "delete an old dataset, then run again. Existing runs are kept."
        )


def check_run_quota(db_path, user_id) -> None:
    """Raise QuotaExceeded when the account may not store another run.
    Checked before validation so a blocked run wastes no work; save_run
    re-checks inside its transaction."""
    with _connect(db_path) as conn:
        _check_run_quota(conn, user_id)


def _source_bytes(conn, user_id) -> tuple[int, int]:
    """(run source bytes, last-file copy bytes) retained for the account."""
    run_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(CAST(r.source_csv_text AS BLOB))), 0)"
        " FROM runs r JOIN datasets d ON d.id = r.dataset_id"
        " WHERE d.user_id = ? AND r.source_csv_text IS NOT NULL",
        (user_id,),
    ).fetchone()[0]
    last_bytes = conn.execute(
        "SELECT COALESCE(SUM(LENGTH(CAST(last_csv_text AS BLOB))), 0)"
        " FROM datasets WHERE user_id = ? AND last_csv_text IS NOT NULL",
        (user_id,),
    ).fetchone()[0]
    return run_bytes, last_bytes


def check_source_quota(db_path, dataset_id, user_id, new_text) -> None:
    """Raise QuotaExceeded when storing this file would grow the account
    past its retained-source cap. Run sources purge to
    MAX_RUN_SOURCE_BYTES_PER_ACCOUNT after every run, so the projected
    total is that purge ceiling plus the last-file copies after this
    file replaces the dataset's previous copy. A run that shrinks the
    total is always allowed, even for a grandfathered account."""
    new_bytes = len(new_text.encode("utf-8"))
    with _connect(db_path) as conn:
        _run_bytes, last_bytes = _source_bytes(conn, user_id)
        row = conn.execute(
            "SELECT LENGTH(CAST(last_csv_text AS BLOB)) FROM datasets"
            " WHERE id = ? AND user_id = ?",
            (dataset_id, user_id),
        ).fetchone()
        replaced = row[0] if row and row[0] is not None else 0
    projected_last = last_bytes - replaced + new_bytes
    projected_total = MAX_RUN_SOURCE_BYTES_PER_ACCOUNT + projected_last
    if (
        projected_total > MAX_SOURCE_BYTES_PER_ACCOUNT
        and projected_last > last_bytes
    ):
        raise QuotaExceeded(
            "Stored file limit reached "
            f"({MAX_SOURCE_BYTES_PER_ACCOUNT // 1_000_000} MB of retained "
            "source files per account during beta). Delete a dataset you "
            "no longer need or check a smaller file, then try again. "
            "Existing files are kept."
        )


def _insert_dataset(
    conn,
    user_id,
    name,
    contract,
    actor_user_id,
    event_type,
    change_summary="Initial version",
    pattern_blocked=False,
    **metadata,
) -> int:
    engine.validate_contract(contract, name=name)
    _check_dataset_quota(conn, user_id)
    workspace_id = _personal_workspace_id(conn, user_id)
    contract_json = json.dumps(contract)
    now = _utc_now()
    dataset_id = conn.execute(
        "INSERT INTO datasets (user_id, name, contract_json, created_at, workspace_id,"
        " pattern_blocked) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, name, contract_json, now, workspace_id, pattern_blocked),
    ).lastrowid
    version_id = conn.execute(
        "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
        " created_by_user_id, change_summary, created_at) VALUES (?, 1, ?, ?, ?, ?)",
        (dataset_id, contract_json, actor_user_id, change_summary, now),
    ).lastrowid
    conn.execute(
        "UPDATE datasets SET current_contract_version_id = ? WHERE id = ?",
        (version_id, dataset_id),
    )
    is_sample = _is_sample_contract(contract)
    if is_sample:
        metadata = {**metadata, "sample": True}
    _audit(
        conn,
        event_type,
        "Contract version 1 created",
        actor_user_id,
        workspace_id,
        dataset_id,
        version_no=1,
        column_count=len(contract.get("columns", [])),
        **metadata,
    )
    if not is_sample:
        # A sample is onboarding help, not activation. It must not take
        # the account's first-contract milestone or inflate the funnel.
        with events.isolated(conn):
            events.contract_saved(
                conn, user_id, dataset_id, clone=event_type == "contract_cloned"
            )
    return dataset_id


def create_dataset(db_path, user_id, name, contract) -> int:
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _insert_dataset(
            conn, user_id, name, contract, user_id, "contract_created"
        )



def create_dataset_once(db_path, user_id, name, contract, token,
                        kind="builder", secret=None, previous_secret="",
                        key_id=None, previous_key_id=None,
                        now=None):
    """Create a dataset at most once per form token.

    Returns (dataset_id, state) where state is "created",
    "replay", "mismatch", or "gone". A double submit, or a
    retry after the success response was lost, replays to the
    dataset the first submit created instead of making a
    second copy. A retry whose fields were edited since the
    first save is a mismatch: nothing is created or changed,
    so the caller can show the edited values back with an
    explicit choice. If the original dataset was deleted,
    the state is gone and nothing is recreated automatically.
    Token claim, dataset creation, and quota consumption share
    one immediate transaction, so concurrent submits cannot
    both create; validation and quota failures happen before
    or roll back with the claim, so they never burn the token.
    The fingerprint carries the form kind (except the builder,
    whose original fingerprint shape is kept so in-flight
    tokens still replay), so a token from one form can never
    replay as another.
    """
    if not token:
        return create_dataset(db_path, user_id, name, contract), "created"
    payload = {"name": name, "contract": contract}
    if kind != "builder":
        payload = {"kind": kind, **payload}
    fingerprint, candidates = _create_fingerprint_candidates(
        secret, previous_secret, kind, user_id, payload,
        key_id=key_id, previous_key_id=previous_key_id,
        now=now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        claimed = _claim_create_token(
            conn, user_id, token, candidates, kind)
        if claimed is not None:
            return claimed
        dataset_id = _insert_dataset(
            conn, user_id, name, contract, user_id,
            "contract_created",
        )
        _record_create_token(
            conn, user_id, token, dataset_id, fingerprint, kind)
        return dataset_id, "created"



def list_datasets(db_path, user_id):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                d.archived_at,
                d.contract_json,
                COUNT(r.id) AS run_count,
                (
                    SELECT r2.score
                    FROM runs r2
                    WHERE r2.dataset_id = d.id
                    ORDER BY r2.created_at DESC, r2.id DESC
                    LIMIT 1
                ) AS last_score
            FROM datasets d
            LEFT JOIN runs r ON r.dataset_id = d.id
            WHERE d.user_id = ?
            GROUP BY d.id
            ORDER BY d.created_at DESC
            """,
            (user_id,),
        ).fetchall()
        datasets = []
        for row in rows:
            dataset = dict(row)
            dataset["is_sample"] = _is_sample_contract_json(
                dataset.pop("contract_json")
            )
            datasets.append(dataset)
        return datasets


def dataset_health(db_path, user_id):
    """One bounded query for the dashboard health overview.

    Every per-dataset fact is a correlated subquery on an indexed
    column (runs and alerts by dataset_id/created_at, schedules and
    settings by primary key), so the cost stays flat per dataset no
    matter how much run history exists. Status words are computed in
    health.py from these stored facts.
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                d.id,
                d.name,
                d.created_at,
                d.archived_at,
                d.contract_json,
                (SELECT COUNT(*) FROM runs r WHERE r.dataset_id = d.id)
                    AS run_count,
                (SELECT r2.score FROM runs r2 WHERE r2.dataset_id = d.id
                 ORDER BY r2.created_at DESC, r2.id DESC LIMIT 1)
                    AS last_score,
                (SELECT r3.errors FROM runs r3 WHERE r3.dataset_id = d.id
                 ORDER BY r3.created_at DESC, r3.id DESC LIMIT 1)
                    AS last_errors,
                (SELECT r3w.warnings FROM runs r3w WHERE r3w.dataset_id = d.id
                 ORDER BY r3w.created_at DESC, r3w.id DESC LIMIT 1)
                    AS last_warnings,
                (SELECT r3a.acknowledged_warnings FROM runs r3a
                 WHERE r3a.dataset_id = d.id
                 ORDER BY r3a.created_at DESC, r3a.id DESC LIMIT 1)
                    AS last_acknowledged_warnings,
                (SELECT MAX(r4.created_at) FROM runs r4
                 WHERE r4.dataset_id = d.id) AS last_run_at,
                (SELECT MAX(r5.created_at) FROM runs r5
                 WHERE r5.dataset_id = d.id
                   AND r5.source IN ('manual', 'api', 'url')
                   AND r5.total_rows > 0) AS last_delivery_at,
                (SELECT r6.duplicate_of_run_id FROM runs r6
                 WHERE r6.dataset_id = d.id
                   AND r6.source IN ('manual', 'api', 'url')
                 ORDER BY r6.created_at DESC, r6.id DESC LIMIT 1)
                    AS last_duplicate_of_run_id,
                (SELECT COUNT(*) FROM alerts a
                 WHERE a.dataset_id = d.id AND a.acknowledged = 0)
                    AS open_alerts,
                sc.enabled AS schedule_enabled,
                sc.interval_minutes AS schedule_interval_minutes,
                sc.next_run_at AS schedule_next_run_at,
                ds.freshness_time,
                ds.freshness_utc_offset_minutes,
                (SELECT GROUP_CONCAT(tag, ',') FROM (
                     SELECT tag FROM dataset_tags
                     WHERE dataset_id = d.id ORDER BY tag))
                    AS tags_csv
            FROM datasets d
            LEFT JOIN schedules sc ON sc.dataset_id = d.id
            LEFT JOIN dataset_settings ds ON ds.dataset_id = d.id
            WHERE d.user_id = ?
            """,
            (user_id,),
        ).fetchall()
        health_rows = []
        for row in rows:
            entry = dict(row)
            entry["is_sample"] = _is_sample_contract_json(
                entry.pop("contract_json")
            )
            entry["schedule_enabled"] = bool(entry["schedule_enabled"])
            tags_csv = entry.pop("tags_csv")
            entry["tags"] = tags_csv.split(",") if tags_csv else []
            health_rows.append(entry)
        return health_rows


def get_dataset(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT d.id, d.user_id, d.name, d.contract_json, d.created_at,"
            " d.pattern_blocked, d.workspace_id, d.current_contract_version_id,"
            " v.version_no AS current_contract_version_no,"
            " d.retention_max_runs, d.retention_days, d.ack_aggregate_cap,"
            " d.ack_aggregate_deviation_cap, d.archived_at"
            " FROM datasets d"
            " LEFT JOIN contract_versions v ON v.id = d.current_contract_version_id"
            " WHERE d.id = ?",
            (dataset_id,),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["contract"] = json.loads(result.pop("contract_json"))
        result["is_sample"] = _is_sample_contract(result["contract"])
        result["pattern_blocked"] = bool(result.get("pattern_blocked", 0))
        return result


def set_pattern_blocked(db_path, dataset_id, blocked, contract_version_id=None):
    """Flag a dataset whose pattern tripped the ReDoS guard.

    The scheduler never re-runs a blocked dataset. Clearing the flag with
    contract_version_id given only succeeds while that version is still
    the dataset's current contract, so a run against a stale snapshot
    cannot unblock an edited dataset. Transitions are audit-logged.
    Returns True when the flag changed.
    """
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE datasets SET pattern_blocked = ?"
            " WHERE id = ? AND pattern_blocked != ?"
            " AND (? IS NULL OR current_contract_version_id = ?)",
            (
                1 if blocked else 0,
                dataset_id,
                1 if blocked else 0,
                contract_version_id,
                contract_version_id,
            ),
        )
        if cur.rowcount == 0:
            return False
        row = conn.execute(
            "SELECT workspace_id FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        event = "dataset_blocked" if blocked else "dataset_unblocked"
        summary = (
            "Dataset blocked by the pattern guard"
            if blocked
            else "Dataset unblocked after a passing check"
        )
        _audit(conn, event, summary, None, row["workspace_id"], dataset_id)
        return True


def is_pattern_blocked(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT pattern_blocked FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        return bool(row and row["pattern_blocked"])


def save_run(
    db_path,
    dataset_id,
    filename,
    result,
    profile=None,
    source="manual",
    contract_version_id=None,
    source_csv_text=None,
    on_save=None,
    content_hash=None,
    duplicate_of_run_id=None,
) -> int:
    """contract_version_id pins the contract the run validated; when it is
    not given, the dataset's current version at save time is pinned."""
    summary = result.get("summary", {})
    errors = summary.get("errors", 0)
    warnings = summary.get("warnings", 0)
    acknowledged_warnings = result.get("acknowledged_warnings", 0)
    excess_warnings = result.get("acknowledgement_excess_warnings", 0)
    aggregate_excess = result.get(
        "acknowledgement_aggregate_excess_warnings", 0
    )
    deviation_excess = result.get(
        "acknowledgement_deviation_excess_warnings", 0
    )
    aggregate_deviation_excess = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    metadata = engine.violation_metadata(result)
    if len(result.get("violations", [])) > engine.MAX_VIOLATIONS:
        metadata["violations_truncated"] = True

    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute(
            "SELECT user_id, current_contract_version_id, contract_json"
            " FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if owner is not None:
            _check_run_quota(conn, owner["user_id"])
        if contract_version_id is None:
            contract_version_id = owner["current_contract_version_id"] if owner else None
        cur = conn.execute(
            """
            INSERT INTO runs
            (dataset_id, filename, score, errors, warnings, acknowledged_warnings, acknowledgement_excess_warnings, acknowledgement_aggregate_excess_warnings, acknowledgement_deviation_excess_warnings, acknowledgement_aggregate_deviation_excess_warnings, total_rows, checks_run, column_stats_json, profile_json, source, created_at, contract_version_id, source_csv_text, violation_metadata_json, content_hash, duplicate_of_run_id, column_sources_json, source_info)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dataset_id,
                engine.shorten(filename, engine.MAX_FILENAME),
                result["score"],
                errors,
                warnings,
                acknowledged_warnings,
                excess_warnings,
                aggregate_excess,
                deviation_excess,
                aggregate_deviation_excess,
                result["total_rows"],
                result["checks_run"],
                json.dumps(result["column_stats"]),
                json.dumps(profile) if profile is not None else None,
                source,
                _utc_now(),
                contract_version_id,
                source_csv_text,
                json.dumps(metadata),
                content_hash,
                duplicate_of_run_id,
                json.dumps(result["column_sources"])
                if result.get("column_sources")
                else None,
                result.get("source_info"),
            ),
        )
        run_id = cur.lastrowid

        for v in result.get("violations", [])[:engine.MAX_VIOLATIONS]:
            conn.execute(
                """
                INSERT INTO violations
                (run_id, row_no, column_name, rule, severity, message, value, acknowledged, group_value, group_by, rule_fingerprint, deviation, expected)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    v.get("row"),
                    v.get("column"),
                    v["rule"],
                    v["severity"],
                    engine.shorten(v["message"]),
                    engine.shorten(v.get("value")),
                    1 if v.get("acknowledged") else 0,
                    engine.shorten(v.get("group")),
                    v.get("group_by"),
                    v.get("rule_fingerprint"),
                    v.get("deviation"),
                    v.get("expected"),
                ),
            )

        timestamp = conn.execute(
            "SELECT created_at FROM runs WHERE id=?", (run_id,)
        ).fetchone()[0]
        if not (owner and _is_sample_contract_json(owner["contract_json"])):
            with events.isolated(conn):
                events.contract_run(conn, dataset_id, result, source, timestamp)
        if on_save is not None:
            on_save(conn, run_id, result)
        return run_id


def list_runs(db_path, dataset_id, limit=20):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.filename, r.score, r.errors, r.warnings,
                   r.acknowledged_warnings, r.total_rows,
                   r.created_at, r.contract_version_id, r.duplicate_of_run_id,
                   v.version_no AS contract_version_no
            FROM runs r
            LEFT JOIN contract_versions v ON v.id = r.contract_version_id
            WHERE r.dataset_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (dataset_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def get_run(db_path, run_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT r.id, r.dataset_id, r.filename, r.score, r.errors, r.warnings,
                   r.acknowledged_warnings, r.acknowledgement_excess_warnings,
                   r.acknowledgement_aggregate_excess_warnings,
                   r.acknowledgement_deviation_excess_warnings,
                   r.acknowledgement_aggregate_deviation_excess_warnings,
                   r.total_rows, r.checks_run, r.column_stats_json, r.profile_json,
                   r.source, r.created_at, r.contract_version_id, r.violation_metadata_json,
                   r.content_hash, r.duplicate_of_run_id, r.column_sources_json, r.source_info,
                   v.version_no AS contract_version_no
            FROM runs r
            LEFT JOIN contract_versions v ON v.id = r.contract_version_id
            WHERE r.id = ?
            """,
            (run_id,),
        ).fetchone()
        if not row:
            return None

        result = dict(row)
        sources_json = result.pop("column_sources_json")
        result["column_sources"] = json.loads(sources_json) if sources_json else {}
        result["column_stats"] = json.loads(result.pop("column_stats_json"))
        profile_json = result.pop("profile_json")
        result["profile"] = json.loads(profile_json) if profile_json else None

        vrows = conn.execute(
            """
            SELECT row_no AS row, column_name AS column, rule, severity, message, value, acknowledged, group_value, group_by, rule_fingerprint, deviation, expected
            FROM violations
            WHERE run_id = ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (run_id, engine.MAX_VIOLATIONS),
        ).fetchall()
        result["violations"] = []
        for v in vrows:
            violation = dict(v)
            if violation.pop("acknowledged", 0):
                violation["acknowledged"] = True
            group_value = violation.pop("group_value", None)
            group_by = violation.pop("group_by", None)
            if group_value is not None:
                violation["group"] = group_value
                violation["group_by"] = group_by
            if violation.get("rule_fingerprint") is None:
                violation.pop("rule_fingerprint", None)
            if violation.get("deviation") is None:
                violation.pop("deviation", None)
            if violation.get("expected") is None:
                violation.pop("expected", None)
            result["violations"].append(violation)
        metadata = result.pop("violation_metadata_json")
        if metadata:
            result.update(json.loads(metadata))
            # Guard totals for share/alert/digest surfaces:
            # counts only, never acknowledged values or group
            # names. Older runs derive them from the detail.
            detail = result.get(
                "acknowledgement_excess_detail"
            )
            if detail is not None and (
                "acknowledgement_guard_reasons" not in result
                or "acknowledgement_excess_reasons" not in result
            ):
                precedence, guards = (
                    engine.guard_reason_totals(detail)
                )
                result.setdefault(
                    "acknowledgement_excess_reasons", precedence
                )
                result.setdefault(
                    "acknowledgement_guard_reasons", guards
                )
            result["acknowledgement_guard_disclosure"] = (
                engine.guard_disclosure(detail)
            )
        else:
            # Legacy runs have no metadata. Aggregate in SQLite so reading
            # one cannot materialize an unbounded violation list, while
            # grouped counts and bad rows remain exact.
            total = conn.execute(
                "SELECT COUNT(*) FROM violations WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            grouped = conn.execute(
                """
                SELECT column_name AS column, rule, severity, acknowledged,
                       COUNT(*) AS count
                FROM violations WHERE run_id = ?
                GROUP BY column_name, rule, severity, acknowledged
                ORDER BY count DESC, column_name, rule, severity
                """,
                (run_id,),
            ).fetchall()
            grouped = [
                {
                    **{k: g[k] for k in ("column", "rule", "severity", "count")},
                    **({"acknowledged": True} if g["acknowledged"] else {}),
                }
                for g in grouped
            ]
            bad_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity != 'warning'
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            warning_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity = 'warning' AND acknowledged = 0
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            acknowledged_rows = conn.execute(
                """
                SELECT DISTINCT row_no FROM violations
                WHERE run_id = ? AND row_no IS NOT NULL
                  AND severity = 'warning' AND acknowledged = 1
                ORDER BY row_no LIMIT ?
                """,
                (run_id, engine.MAX_ROWS + 1),
            ).fetchall()
            result.update({
                "violations_total": total,
                "violations_truncated": total > len(result["violations"]),
                "violations_summary": grouped,
                "bad_rows": [row[0] for row in bad_rows],
                "warning_rows": [row[0] for row in warning_rows],
                "acknowledged_warning_rows": [
                    row[0] for row in acknowledged_rows
                ],
            })
        return result

def latest_runs(db_path, user_id, limit=10):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.id, r.dataset_id, d.name AS dataset_name, r.filename,
                   r.score, r.errors, r.warnings, r.acknowledged_warnings,
                   r.total_rows, r.created_at
            FROM runs r
            JOIN datasets d ON d.id = r.dataset_id
            WHERE d.user_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def set_last_csv(db_path, dataset_id, text, filename):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE datasets SET last_csv_text = ?, last_filename = ? WHERE id = ?",
            (text, engine.shorten(filename, engine.MAX_FILENAME), dataset_id),
        )


def get_last_csv(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_csv_text, last_filename FROM datasets WHERE id = ?",
            (dataset_id,),
        ).fetchone()
        if not row or row["last_csv_text"] is None:
            return None
        return {"text": row["last_csv_text"], "filename": row["last_filename"]}


def upsert_schedule(db_path, dataset_id, interval_minutes, enabled):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, next_run_at FROM schedules WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
        if row is None:
            next_run_at = None
            if enabled:
                next_run_at = _add_minutes(_utc_now(), interval_minutes)
            cur = conn.execute(
                """
                INSERT INTO schedules
                (dataset_id, interval_minutes, enabled, next_run_at)
                VALUES (?, ?, ?, ?)
                """,
                (dataset_id, interval_minutes, 1 if enabled else 0, next_run_at),
            )
            schedule_id = cur.lastrowid
        else:
            schedule_id = row["id"]
            next_run_at = row["next_run_at"]
            if enabled and next_run_at is None:
                next_run_at = _add_minutes(_utc_now(), interval_minutes)
            conn.execute(
                """
                UPDATE schedules
                SET interval_minutes = ?, enabled = ?, next_run_at = ?
                WHERE id = ?
                """,
                (interval_minutes, 1 if enabled else 0, next_run_at, schedule_id),
            )
    return get_schedule(db_path, dataset_id)


def _add_minutes(iso, minutes):
    from datetime import timedelta

    when = datetime.fromisoformat(iso)
    return (when + timedelta(minutes=minutes)).isoformat()


def get_schedule(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, dataset_id, interval_minutes, enabled, last_run_at, next_run_at
            FROM schedules WHERE dataset_id = ?
            """,
            (dataset_id,),
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        return result


def list_due_schedules(db_path, now_iso):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.dataset_id, s.interval_minutes, s.enabled,
                   s.last_run_at, s.next_run_at
            FROM schedules s
            JOIN datasets d ON d.id = s.dataset_id
            WHERE s.enabled = 1 AND d.archived_at IS NULL
              AND (s.next_run_at IS NULL OR s.next_run_at <= ?)
            ORDER BY s.next_run_at ASC, s.id ASC
            """,
            (now_iso,),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["enabled"] = bool(result["enabled"])
            results.append(result)
        return results


def touch_schedule(db_path, schedule_id, last_run_at, next_run_at):
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE schedules SET last_run_at = ?, next_run_at = ? WHERE id = ?",
            (last_run_at, next_run_at, schedule_id),
        )


def set_alert_rules(
    db_path, dataset_id, score_below, errors_above, warnings_above=None
):
    """warnings_above None (the default) means warnings never alert."""
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO alert_rules
                (dataset_id, score_below, errors_above, warnings_above)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(dataset_id) DO UPDATE SET
                score_below = excluded.score_below,
                errors_above = excluded.errors_above,
                warnings_above = excluded.warnings_above
            """,
            (dataset_id, score_below, errors_above, warnings_above),
        )


def get_alert_rules(db_path, dataset_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT score_below, errors_above, warnings_above"
            " FROM alert_rules WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
        if not row:
            return {
                "score_below": None,
                "errors_above": None,
                "warnings_above": None,
            }
        return {
            "score_below": row["score_below"],
            "errors_above": row["errors_above"],
            "warnings_above": row["warnings_above"],
        }


def recent_deliveries(db_path, dataset_id, limit=30):
    """Newest real deliveries (manual/API/URL runs with rows), for
    threshold suggestions. Scheduled re-checks never count."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT score, errors, created_at FROM runs
            WHERE dataset_id = ?
              AND source IN ('manual', 'api', 'url')
              AND total_rows > 0
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (dataset_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def digest_rows(db_path, user_id, since_iso):
    """Per-dataset weekly aggregates in one bounded query.

    Every fact is a correlated subquery on indexed dataset_id columns,
    like dataset_health. A delivery is a manual/API/URL run with rows
    created after since_iso. Share links opened counts distinct links
    whose most recent open falls in the window (open_count itself is
    cumulative, so individual opens in the window are not knowable).
    """
    delivery = """
        r.dataset_id = d.id
        AND r.source IN ('manual', 'api', 'url')
        AND r.total_rows > 0
        AND r.created_at > ?
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT
                d.id,
                d.name,
                d.contract_json,
                (SELECT COUNT(*) FROM runs r WHERE {delivery})
                    AS deliveries,
                (SELECT AVG(r.score) FROM runs r WHERE {delivery})
                    AS avg_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at ASC, r.id ASC LIMIT 1)
                    AS first_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at DESC, r.id DESC LIMIT 1)
                    AS last_score,
                (SELECT MAX(r.created_at) FROM runs r WHERE {delivery})
                    AS last_delivery_at,
                (SELECT COALESCE(SUM(r.warnings), 0) FROM runs r
                 WHERE {delivery})
                    AS warnings_total,
                (SELECT COALESCE(SUM(r.acknowledged_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledged_warnings_total,
                (SELECT COALESCE(
                    SUM(r.acknowledgement_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_deviation_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_deviation_excess_total,
                (SELECT COUNT(*) FROM alerts a
                 WHERE a.dataset_id = d.id AND a.created_at > ?)
                    AS alerts_fired,
                (SELECT COUNT(*) FROM share_links sl
                 JOIN runs sr ON sr.id = sl.run_id
                 WHERE sr.dataset_id = d.id
                   AND sl.last_opened_at IS NOT NULL
                   AND sl.last_opened_at > ?)
                    AS share_links_opened
            FROM datasets d
            WHERE d.user_id = ?
            """,
            (since_iso,) * 13 + (user_id,),
        ).fetchall()
        result = []
        for row in rows:
            entry = dict(row)
            entry["is_sample"] = _is_sample_contract_json(
                entry.pop("contract_json")
            )
            entry["acknowledgement_excess_reasons"] = {}
            entry["acknowledgement_guard_reasons"] = {}
            entry["acknowledgement_guard_derived_runs"] = 0
            result.append(entry)
        # Guard totals across the window's deliveries, from
        # the stored excess detail (counts only). Only runs
        # with excess carry detail, so this stays small.
        by_id = {entry["id"]: entry for entry in result}
        detail_rows = conn.execute(
            """
            SELECT r.dataset_id, r.violation_metadata_json
            FROM runs r
            JOIN datasets d ON d.id = r.dataset_id
            WHERE d.user_id = ?
              AND r.source IN ('manual', 'api', 'url')
              AND r.total_rows > 0
              AND r.created_at > ?
              AND r.acknowledgement_excess_warnings > 0
              AND r.violation_metadata_json IS NOT NULL
            """,
            (user_id, since_iso),
        ).fetchall()
        for dataset_id, metadata_json in detail_rows:
            entry = by_id.get(dataset_id)
            if entry is None:
                continue
            try:
                detail = json.loads(metadata_json).get(
                    "acknowledgement_excess_detail", []
                )
            except (TypeError, ValueError):
                continue
            precedence, guards = engine.guard_reason_totals(
                detail
            )
            # Older runs stored excess detail before guard
            # reasons existed. Each such excess warning
            # demonstrably fired at least its precedence
            # guard, so the precedence counts are a floor for
            # the guard counts: derive that floor from the
            # stored detail (never recomputed from raw
            # files) and label the run derived, so the
            # digest can say these guard counts are a
            # minimum, not exact.
            derived = False
            for item in detail or []:
                reasons = item.get("reasons") or {}
                if reasons and "guard_reasons" not in item:
                    derived = True
                    for reason, count in reasons.items():
                        if count:
                            guards[reason] = (
                                guards.get(reason, 0) + count
                            )
            if derived:
                entry[
                    "acknowledgement_guard_derived_runs"
                ] += 1
            for target, totals in (
                (
                    entry["acknowledgement_excess_reasons"],
                    precedence,
                ),
                (
                    entry["acknowledgement_guard_reasons"],
                    guards,
                ),
            ):
                for reason, count in totals.items():
                    target[reason] = (
                        target.get(reason, 0) + count
                    )
        for entry in result:
            for key in (
                "acknowledgement_excess_reasons",
                "acknowledgement_guard_reasons",
            ):
                entry[key] = {
                    reason: entry[key][reason]
                    for reason in engine.GUARD_REASON_ORDER
                    if reason in entry[key]
                }
        return result


def create_alert(db_path, dataset_id, run_id, rule, message, dedupe_key=None):
    """Returns the new alert id, or None when dedupe_key already exists."""
    with _connect(db_path) as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO alerts
                (dataset_id, run_id, rule, message, created_at, dedupe_key)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (dataset_id, run_id, rule, message, _utc_now(), dedupe_key),
            )
        except sqlite3.IntegrityError:
            if dedupe_key is None:
                raise
            return None
        dataset = conn.execute(
            "SELECT contract_json FROM datasets WHERE id = ?", (dataset_id,)
        ).fetchone()
        if not (dataset and _is_sample_contract_json(dataset["contract_json"])):
            with events.isolated(conn):
                events.record(
                    conn,
                    "alert_fired",
                    {
                        "rule_kind": rule
                        if rule in events.ENUMS["rule_kind"]
                        else "other"
                    },
                    dataset_id=dataset_id,
                )
        return cur.lastrowid


def list_alerts(db_path, user_id, limit=50):
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.dataset_id, a.run_id, a.rule, a.message,
                   a.created_at, a.acknowledged, d.name AS dataset_name
            FROM alerts a
            JOIN datasets d ON d.id = a.dataset_id
            WHERE d.user_id = ?
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["acknowledged"] = bool(result["acknowledged"])
            results.append(result)
        return results


def unread_alert_count(db_path, user_id) -> int:
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM alerts a
            JOIN datasets d ON d.id = a.dataset_id
            WHERE d.user_id = ? AND a.acknowledged = 0
            """,
            (user_id,),
        ).fetchone()
        return row["n"]


def acknowledge_alert(db_path, alert_id, user_id) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE alerts SET acknowledged = 1
            WHERE id = ? AND dataset_id IN (
                SELECT id FROM datasets WHERE user_id = ?
            )
            """,
            (alert_id, user_id),
        )
        return cur.rowcount > 0


# ---- contract versions, clone, delete, retention, account (T2) ---------------


def _column_diff(old_columns, new_columns):
    old = {c["name"]: c for c in old_columns}
    new = {c["name"]: c for c in new_columns}
    return {
        "columns_added": len(new.keys() - old.keys()),
        "columns_removed": len(old.keys() - new.keys()),
        "columns_changed": sum(1 for k in old.keys() & new.keys() if old[k] != new[k]),
    }


def update_dataset_contract(
    db_path, dataset_id, user_id, name, contract, change_summary=None,
    return_changed=False,
):
    """Save an edited contract as a new immutable version and make it current.

    Old version rows are never updated. Editing alone leaves pattern_blocked
    as it is: only a passing run against the new version clears it.
    Returns the new version number, or None when the user does not own it.
    With return_changed, returns (version_number, changed) instead.

    A save whose contract checks exactly what the current version
    checks creates no version: acknowledgements are bound to the
    version, and a no-op edit must not reactivate them. Cosmetic
    differences (allowed-list order, explicit-versus-omitted
    defaults) are no-ops too. A rename alone updates the dataset
    name without a version for the same reason.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        engine.validate_contract(contract, name=name)
        old_contract = json.loads(row["contract_json"])
        if engine.contracts_semantically_equal(contract, old_contract):
            if name != row["name"]:
                conn.execute(
                    "UPDATE datasets SET name = ? WHERE id = ?",
                    (name, dataset_id),
                )
            current_no = conn.execute(
                "SELECT MAX(version_no) FROM contract_versions"
                " WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchone()[0] or 0
            _audit(
                conn,
                "contract_save_unchanged",
                "Contract save made no effective change",
                user_id,
                row["workspace_id"],
                dataset_id,
                version_no=current_no,
                name_changed=name != row["name"],
            )
            return (current_no, False) if return_changed else current_no
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
            " created_by_user_id, change_summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                (change_summary or "").strip()[:200] or None,
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET name = ?, contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (name, contract_json, version_id, dataset_id),
        )
        old_columns = old_contract.get("columns", [])
        converted_from_sample = _is_sample_contract(
            old_contract
        ) and not _is_sample_contract(contract)
        audit_metadata = _column_diff(old_columns, contract.get("columns", []))
        if converted_from_sample:
            audit_metadata["converted_from_sample"] = True
        _audit(
            conn,
            "contract_edited",
            f"Contract version {new_no} created",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            name_changed=name != row["name"],
            **audit_metadata,
        )
        if converted_from_sample:
            # Editing the sample into a real contract is the activation
            # point that sample creation deliberately did not count.
            with events.isolated(conn):
                events.contract_saved(conn, user_id, dataset_id)
        return (new_no, True) if return_changed else new_no


def warning_allowed_suggestions(db_path, dataset_id, contract, limit=20):
    """New allowed-list values seen as warnings on the latest run.

    Returns [{column, value, count}] for values that broke a
    warning-severity allowed list and are not in the current contract,
    so the owner can accept a legitimate new value in one click.
    Only the latest run counts; older runs may predate the contract.
    """
    columns = {
        column.get("name"): column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict)
    }
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id FROM runs WHERE dataset_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return []
        rows = conn.execute(
            """
            SELECT column_name AS column, value, COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND rule = 'allowed'
              AND severity = 'warning' AND value IS NOT NULL
            GROUP BY column_name, value
            ORDER BY count DESC, column_name, value
            LIMIT ?
            """,
            (latest["id"], limit * 2),
        ).fetchall()
    suggestions = []
    for row in rows:
        column = columns.get(row["column"])
        if column is None or engine.column_rule_severity(
            column, "allowed"
        ) != "warning":
            continue
        if row["value"] in (column.get("allowed") or []):
            continue
        suggestions.append(
            {
                "column": row["column"],
                "value": row["value"],
                "count": row["count"],
                "run_id": latest["id"],
            }
        )
        if len(suggestions) >= limit:
            break
    return suggestions


def add_allowed_value(
    db_path, dataset_id, user_id, column_name, value, run_id=None
):
    """Add one value to an allowed list whose rule is warning severity.

    Saves a new immutable contract version and an audit entry, like a
    contract edit. Returns (new_version_no, None) on success or
    (None, plain_error). Guards: owner only, the column exists, its
    severity is warning, it has an allowed list, the value is new and
    within the contract limits (validate_contract re-checks all caps).
    The audit metadata carries counts and version numbers only, never
    the value itself.
    """
    if not isinstance(value, str) or not value or len(value) > engine.MAX_ALLOWED_VALUE:
        return None, "That value cannot be added to the allowed list."
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
        target = None
        for column in contract.get("columns", []):
            if isinstance(column, dict) and column.get("name") == column_name:
                target = column
                break
        if target is None:
            return None, "That column is not in the current contract."
        if engine.column_rule_severity(target, "allowed") != "warning":
            return None, (
                "One-click add is only for warning-severity "
                "allowed-values rules. Edit the contract to change "
                "an error rule."
            )
        allowed = target.get("allowed")
        if not allowed:
            return None, "That column has no allowed-values list."
        if value in allowed:
            return None, "That value is already allowed."
        if run_id is not None:
            latest = conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY created_at DESC, id DESC LIMIT 1",
                (dataset_id,),
            ).fetchone()
            if latest is None or latest["id"] != run_id:
                return None, (
                    "A newer run has arrived since this suggestion. "
                    "Review the latest run before adding values."
                )
        if not engine.value_satisfies_column(target, value):
            return None, (
                "That value breaks another rule on this column "
                "(type, range, or pattern), so it cannot be allowed "
                "without editing the contract."
            )
        target["allowed"] = [*allowed, value]
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no, contract_json,"
            " created_by_user_id, change_summary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                "Allowed value added from a warning",
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (contract_json, version_id, dataset_id),
        )
        _audit(
            conn,
            "allowed_value_added",
            f"Allowed value added; contract version {new_no} created",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            allowed_count=len(target["allowed"]),
        )
        return new_no, None


def list_contract_versions(db_path, dataset_id, user_id, limit=None):
    """Newest first, or None when the user does not own the dataset."""
    with _connect(db_path) as conn:
        if _owned_dataset(conn, dataset_id, user_id) is None:
            return None
        rows = conn.execute(
            "SELECT id, dataset_id, version_no, contract_json, created_by_user_id,"
            " change_summary, created_at FROM contract_versions"
            " WHERE dataset_id = ? ORDER BY version_no DESC LIMIT ?",
            (dataset_id, -1 if limit is None else limit),
        ).fetchall()
    versions = []
    for row in rows:
        version = dict(row)
        version["contract"] = json.loads(version.pop("contract_json"))
        versions.append(version)
    return versions


def get_contract_version(db_path, version_id, user_id):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT v.id, v.dataset_id, v.version_no, v.contract_json,"
            " v.created_by_user_id, v.change_summary, v.created_at"
            " FROM contract_versions v JOIN datasets d ON d.id = v.dataset_id"
            " WHERE v.id = ? AND d.user_id = ?",
            (version_id, user_id),
        ).fetchone()
    if row is None:
        return None
    version = dict(row)
    version["contract"] = json.loads(version.pop("contract_json"))
    return version


def _clone_payload(conn, dataset_id, user_id, new_name):
    """(name, contract, pattern_blocked) a clone would create,
    or None when the user does not own the source."""
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None
    name = (new_name or "").strip() or f"Copy of {row['name']}"[:engine.MAX_NAME]
    contract = json.loads(row["contract_json"])
    contract.pop("sample", None)
    contract["name"] = name
    return name, contract, row["pattern_blocked"]


def clone_dataset(db_path, dataset_id, user_id, new_name=None):
    """Copy the current contract and pattern block into a new dataset.
    Returns the new id, or None when the user does not own the source."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _clone_payload(conn, dataset_id, user_id, new_name)
        if payload is None:
            return None
        name, contract, pattern_blocked = payload
        return _insert_dataset(
            conn,
            user_id,
            name,
            contract,
            user_id,
            "contract_cloned",
            change_summary=f"Cloned from dataset {dataset_id}",
            pattern_blocked=pattern_blocked,
            source_dataset_id=dataset_id,
        )


def clone_dataset_once(db_path, dataset_id, user_id, new_name, token,
                       secret=None, previous_secret="",
                       key_id=None, previous_key_id=None,
                       now=None):
    """Clone at most once per form token, with the same
    created/replay/mismatch/gone semantics as
    create_dataset_once. Returns (new_id, state), or
    (None, "missing") when the user does not own the source
    and the token never claimed a clone. The fingerprint
    covers the source, the resulting name, and the contract
    as it stands at submit time, so an edited retry (a
    different name, or a source edited since the first clone)
    is a mismatch, never a silent second copy. A claimed
    token replays even if the source was deleted since; a
    deleted clone is gone and never auto-recreated.
    """
    if not token:
        new_id = clone_dataset(db_path, dataset_id, user_id, new_name)
        return new_id, "created" if new_id is not None else "missing"
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        payload = _clone_payload(conn, dataset_id, user_id, new_name)
        if payload is None:
            # Source gone or not owned: a claimed token still
            # answers replay/mismatch/gone for its clone. The
            # fingerprint cannot be recomputed without the
            # source, so an alive clone replays as-is.
            claimed = _claim_create_token(
                conn, user_id, token, None, "clone",
                source_id=dataset_id,
                result_name=(new_name or "").strip() or None)
            if claimed is not None:
                return claimed
            return None, "missing"
        name, contract, pattern_blocked = payload
        clone_payload = {
            "kind": "clone", "source": dataset_id,
            "name": name, "contract": contract,
        }
        fingerprint, candidates = \
            _create_fingerprint_candidates(
                secret, previous_secret, "clone", user_id,
                clone_payload, key_id=key_id,
                previous_key_id=previous_key_id, now=now)
        claimed = _claim_create_token(
            conn, user_id, token, candidates, "clone",
            source_id=dataset_id, result_name=name)
        if claimed is not None:
            return claimed
        new_id = _insert_dataset(
            conn,
            user_id,
            name,
            contract,
            user_id,
            "contract_cloned",
            change_summary=f"Cloned from dataset {dataset_id}",
            pattern_blocked=pattern_blocked,
            source_dataset_id=dataset_id,
        )
        _record_create_token(
            conn, user_id, token, new_id, fingerprint, "clone",
            source_id=dataset_id, result_name=name)
        return new_id, "created"


def _delete_dataset_rows(conn, dataset_id):
    with events.isolated(conn):
        conn.execute(
            "UPDATE measurement_events SET dataset_id=NULL WHERE dataset_id=?",
            (dataset_id,),
        )
    run_ids = "SELECT id FROM runs WHERE dataset_id = ?"
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id IN"
        " (SELECT id FROM warning_acknowledgements"
        "  WHERE dataset_id = ?)",
        (dataset_id,),
    )
    conn.execute(
        "DELETE FROM ack_matched_history WHERE acknowledgement_id IN"
        " (SELECT id FROM warning_acknowledgements"
        "  WHERE dataset_id = ?)",
        (dataset_id,),
    )
    conn.execute(
        "DELETE FROM ack_refill_slots WHERE dataset_id = ?",
        (dataset_id,),
    )
    conn.execute(f"DELETE FROM violations WHERE run_id IN ({run_ids})", (dataset_id,))
    conn.execute(f"DELETE FROM share_links WHERE run_id IN ({run_ids})", (dataset_id,))
    # Breaker state lives in monitor's table, created lazily;
    # purge the row with the dataset so no orphan pause is
    # left behind (track CJ).
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_circuit'"
    ).fetchone():
        conn.execute(
            "DELETE FROM webhook_circuit WHERE dataset_id = ?",
            (dataset_id,),
        )
    # Exact dropped counters go with the dataset (track CK);
    # guarded like the breaker for pre-counter databases.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_delivery_counters'"
    ).fetchone():
        conn.execute(
            "DELETE FROM webhook_delivery_counters"
            " WHERE dataset_id = ?",
            (dataset_id,),
        )
    for table in (
        "alerts",
        "alert_rules",
        "schedules",
        "runs",
        "contract_versions",
        "dataset_settings",
        "webhook_signing_secrets",
        "webhook_deliveries",
        "ingest_idempotency",
        "dataset_tags",
        "warning_acknowledgements",
        "group_rename_dismissals",
        "group_rename_transitions",
    ):
        conn.execute(f"DELETE FROM {table} WHERE dataset_id = ?", (dataset_id,))
    conn.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))


def delete_dataset(db_path, dataset_id, user_id) -> bool:
    """Owner only: remove the dataset and everything hanging off it in one
    transaction. Returns False (and deletes nothing) for anyone else."""
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        run_count = conn.execute(
            "SELECT COUNT(*) FROM runs WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()[0]
        _delete_dataset_rows(conn, dataset_id)
        _audit(
            conn,
            "dataset_deleted",
            "Dataset deleted",
            user_id,
            row["workspace_id"],
            dataset_id,
            runs_deleted=run_count,
        )
        return True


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


def _export_page_meta(name, page, included, total):
    """Page fields for one capped export list. has_more means a
    later page holds rows this file does not; truncated means this
    file alone does not contain the whole list."""
    size = EXPORT_PAGE_SIZES[name]
    return {
        f"{name}_page": page,
        f"{name}_page_size": size,
        f"{name}_has_more": total > (page - 1) * size + included,
    }


def export_account(db_path, user_id, since=None, until=None,
                   pages=None, dataset_id=None):
    """Everything the account owns, minus credentials, session data, and the
    stored CSV text. Scoped to user_id by construction.

    since/until (ISO timestamps, inclusive) bound every dated list
    and its total; totals always count the range, never rows the
    range excluded. pages maps a list name (see EXPORT_PAGE_SIZES)
    to a 1-based page; page 1 is the newest page and the default,
    so an unparameterized export is unchanged apart from the added
    page and rollup fields. A top-level truncation_summary lists
    every list this file does not fully contain, nested lists
    included, with included vs total."""
    pages = dict(pages or {})
    for name, page in pages.items():
        if name not in EXPORT_PAGE_SIZES:
            raise ValueError(f"Unknown export list: {name}")
        if not isinstance(page, int) or isinstance(page, bool) \
                or page < 1:
            raise ValueError(f"Export page for {name} must be "
                             "a whole number from 1.")

    def page_of(name):
        return pages.get(name, 1)

    def offset_of(name):
        return (page_of(name) - 1) * EXPORT_PAGE_SIZES[name]

    def ranged(column):
        clause, params = "", []
        if since:
            clause += f" AND {column} >= ?"
            params.append(since)
        if until:
            clause += f" AND {column} <= ?"
            params.append(until)
        return clause, params

    with _connect(db_path) as conn:
        # One read snapshot for the whole file: counts, rows, and
        # the rollup agree even while deliveries land.
        conn.execute("BEGIN")
        user = conn.execute(
            "SELECT id, username, created_at, measurement_source, email, email_verified_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if user is None:
            return None
        workspace = conn.execute(
            "SELECT id, name, created_at FROM workspaces WHERE owner_user_id = ?"
            " ORDER BY id LIMIT 1",
            (user_id,),
        ).fetchone()
        # Dataset shells are never date-filtered: a ranged export
        # still names every dataset its dated lists belong to.
        # The range bounds the dated lists inside each dataset.
        dataset_scope = ""
        dataset_params = []
        if dataset_id is not None:
            dataset_scope = " AND id = ?"
            dataset_params = [dataset_id]
        datasets_total = conn.execute(
            "SELECT COUNT(*) FROM datasets WHERE user_id = ?"
            + dataset_scope,
            (user_id, *dataset_params),
        ).fetchone()[0]
        runs_budget = EXPORT_MAX_RUNS_TOTAL
        versions_budget = EXPORT_MAX_VERSIONS_TOTAL
        datasets = []
        for d in conn.execute(
            "SELECT d.id, d.name, d.contract_json, d.created_at, d.workspace_id,"
            " d.pattern_blocked, d.retention_max_runs, d.retention_days,"
            " d.archived_at,"
            " d.last_filename, v.version_no AS current_contract_version_no"
            " FROM datasets d"
            " LEFT JOIN contract_versions v ON v.id = d.current_contract_version_id"
            " WHERE d.user_id = ?"
            + dataset_scope.replace("id =", "d.id =")
            + " ORDER BY d.id LIMIT ? OFFSET ?",
            (user_id, *dataset_params, EXPORT_MAX_DATASETS,
             offset_of("datasets")),
        ).fetchall():
            dataset_id = d["id"]
            v_clause, v_params = ranged("created_at")
            versions_total = conn.execute(
                "SELECT COUNT(*) FROM contract_versions"
                " WHERE dataset_id = ?" + v_clause,
                (dataset_id, *v_params),
            ).fetchone()[0]
            versions = [
                {
                    "version_no": v["version_no"],
                    "created_at": v["created_at"],
                    "change_summary": v["change_summary"],
                    "contract": json.loads(v["contract_json"]),
                }
                for v in conn.execute(
                    "SELECT version_no, created_at, change_summary, contract_json"
                    " FROM contract_versions WHERE dataset_id = ?"
                    + v_clause
                    + " ORDER BY version_no DESC, id DESC"
                    " LIMIT ? OFFSET ?",
                    (
                        dataset_id, *v_params,
                        min(EXPORT_MAX_VERSIONS_PER_DATASET,
                            versions_budget),
                        offset_of("contract_versions"),
                    ),
                )
            ][::-1]
            versions_budget -= len(versions)
            schedule = conn.execute(
                "SELECT interval_minutes, enabled, last_run_at, next_run_at"
                " FROM schedules WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchone()
            rules = conn.execute(
                "SELECT score_below, errors_above, warnings_above FROM alert_rules WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchone()
            settings = conn.execute(
                "SELECT source_url, source_header_name, source_header_host,"
                " webhook_url, freshness_time,"
                " freshness_utc_offset_minutes, row_count_change_pct, email_alerts,"
                " expected_interval_days"
                " FROM dataset_settings WHERE dataset_id = ?",
                (dataset_id,),
            ).fetchone()
            r_clause, r_params = ranged("created_at")
            runs_total = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE dataset_id = ?"
                + r_clause,
                (dataset_id, *r_params),
            ).fetchone()[0]
            runs = [
                dict(r)
                for r in conn.execute(
                    "SELECT r.id, r.filename, r.score, r.errors, r.warnings,"
                    " r.acknowledged_warnings,"
                    " r.total_rows, r.checks_run, r.source, r.created_at,"
                    " r.duplicate_of_run_id,"
                    " r.violation_metadata_json,"
                    " (SELECT COUNT(*) FROM violations"
                    "  WHERE run_id = r.id)"
                    "  AS violations_included,"
                    " v.version_no AS contract_version_no"
                    " FROM runs r"
                    " LEFT JOIN contract_versions v ON v.id = r.contract_version_id"
                    " WHERE r.dataset_id = ?"
                    + r_clause.replace("created_at", "r.created_at")
                    + " ORDER BY r.created_at DESC, r.id DESC"
                    " LIMIT ? OFFSET ?",
                    (dataset_id, *r_params,
                     min(EXPORT_MAX_RUNS_PER_DATASET, runs_budget),
                     offset_of("runs")),
                )
            ][::-1]
            runs_budget -= len(runs)
            for run in runs:
                metadata = json.loads(
                    run.pop("violation_metadata_json") or "{}"
                )
                run["violations_total"] = metadata.get(
                    "violations_total",
                    run["violations_included"],
                )
                run["violations_truncated"] = bool(
                    metadata.get("violations_truncated")
                ) or (
                    run["violations_total"]
                    > run["violations_included"]
                )
            # Every capped list carries included vs total, so
            # a capped export never looks complete.
            w_clause, w_params = ranged("created_at")
            webhook_total = conn.execute(
                "SELECT COUNT(*) FROM webhook_deliveries"
                " WHERE dataset_id = ?" + w_clause,
                (dataset_id, *w_params),
            ).fetchone()[0]
            webhook_deliveries = [
                dict(row)
                for row in conn.execute(
                    "SELECT alert_id, is_test, is_probe, outcome,"
                    " http_status, error_type, attempts, created_at"
                    " FROM webhook_deliveries WHERE dataset_id = ?"
                    + w_clause
                    + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    (dataset_id, *w_params,
                     WEBHOOK_LOG_KEEP_PER_DATASET,
                     offset_of("webhook_deliveries")),
                )
            ]
            a_clause, a_params = ranged("created_at")
            acks_total = conn.execute(
                "SELECT COUNT(*) FROM warning_acknowledgements"
                " WHERE dataset_id = ?" + a_clause,
                (dataset_id, *a_params),
            ).fetchone()[0]
            acknowledgements = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, column_name, rule, value, note,"
                    " scope, expires_at, consumed_at,"
                    " consumed_run_id, revoked_at, created_at,"
                    " observed_count, ceiling, group_value,"
                    " observed_deviation, deviation_bound,"
                    " deviation_bounds_by_group,"
                    " materiality_percent, backfilled_at,"
                    " backfill_provisional_until,"
                    " backfill_confirmed_at,"
                    " backfill_declined_at,"
                    " review_deadline_at, review_snoozed_at,"
                    " review_snooze_reason,"
                    " provisional_basis, review_basis,"
                    " last_refill_at"
                    " FROM warning_acknowledgements"
                    " WHERE dataset_id = ?" + a_clause
                    + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    (dataset_id, *a_params,
                     EXPORT_MAX_ACKS_PER_DATASET,
                     offset_of("warning_acknowledgements")),
                )
            ]
            h_clause, h_params = ranged("h.created_at")
            history_total = conn.execute(
                "SELECT COUNT(*) FROM ack_snapshot_history h"
                " JOIN warning_acknowledgements a"
                "  ON a.id = h.acknowledgement_id"
                " WHERE a.dataset_id = ?" + h_clause,
                (dataset_id, *h_params),
            ).fetchone()[0]
            snapshot_history = [
                dict(row)
                for row in conn.execute(
                    "SELECT h.acknowledgement_id,"
                    " h.kind, h.event, h.basis_json,"
                    " h.window_days, h.operative_date,"
                    " h.created_at"
                    " FROM ack_snapshot_history h"
                    " JOIN warning_acknowledgements a"
                    "  ON a.id = h.acknowledgement_id"
                    " WHERE a.dataset_id = ?" + h_clause
                    + " ORDER BY h.id DESC LIMIT ? OFFSET ?",
                    (dataset_id, *h_params,
                     EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET,
                     offset_of(
                         "acknowledgement_snapshot_history")),
                )
            ]
            s_clause, s_params = ranged("updated_at")
            slots_total = conn.execute(
                "SELECT COUNT(*) FROM ack_refill_slots"
                " WHERE dataset_id = ?" + s_clause,
                (dataset_id, *s_params),
            ).fetchone()[0]
            refill_slots = [
                dict(row)
                for row in conn.execute(
                    "SELECT column_name, rule,"
                    " queue_time, updated_at"
                    " FROM ack_refill_slots"
                    " WHERE dataset_id = ?" + s_clause
                    + " ORDER BY column_name, rule"
                    " LIMIT ? OFFSET ?",
                    (dataset_id, *s_params,
                     EXPORT_MAX_REFILL_SLOTS_PER_DATASET,
                     offset_of("acknowledgement_refill_slots")),
                )
            ]
            datasets.append(
                {
                    "id": dataset_id,
                    "name": d["name"],
                    "created_at": d["created_at"],
                    "workspace_id": d["workspace_id"],
                    "pattern_blocked": bool(d["pattern_blocked"]),
                    "archived_at": d["archived_at"],
                    "current_contract_version_no": d["current_contract_version_no"],
                    "contract": json.loads(d["contract_json"]),
                    "contract_versions": versions,
                    "contract_versions_total": versions_total,
                    "contract_versions_included": len(versions),
                    "contract_versions_truncated": versions_total > len(versions),
                    **_export_page_meta(
                        "contract_versions",
                        page_of("contract_versions"),
                        len(versions), versions_total),
                    "retention": {
                        "max_runs": d["retention_max_runs"],
                        "days": d["retention_days"],
                    },
                    "last_filename": d["last_filename"],
                    "tags": [
                        row[0]
                        for row in conn.execute(
                            "SELECT tag FROM dataset_tags"
                            " WHERE dataset_id = ? ORDER BY tag",
                            (dataset_id,),
                        )
                    ],
                    "schedule": dict(schedule) if schedule else None,
                    "alert_rules": dict(rules) if rules else None,
                    "recurring_settings": dict(settings) if settings else None,
                    # Delivery outcomes only; the log stores no URL or payload.
                    "webhook_deliveries": webhook_deliveries,
                    "warning_acknowledgements": acknowledgements,
                    # Append-only cadence snapshot history:
                    # basis, window, dates, event. No
                    # acknowledged values or group names.
                    "acknowledgement_snapshot_history": (
                        snapshot_history
                    ),
                    "runs": runs,
                    "runs_total": runs_total,
                    "runs_included": len(runs),
                    "runs_truncated": runs_total > len(runs),
                    **_export_page_meta(
                        "runs", page_of("runs"),
                        len(runs), runs_total),
                    "webhook_deliveries_total": webhook_total,
                    "webhook_deliveries_included": len(
                        webhook_deliveries),
                    "webhook_deliveries_truncated": (
                        webhook_total > len(webhook_deliveries)
                    ),
                    **_export_page_meta(
                        "webhook_deliveries",
                        page_of("webhook_deliveries"),
                        len(webhook_deliveries), webhook_total),
                    "warning_acknowledgements_total": acks_total,
                    "warning_acknowledgements_included": len(
                        acknowledgements),
                    "warning_acknowledgements_truncated": (
                        acks_total > len(acknowledgements)
                    ),
                    **_export_page_meta(
                        "warning_acknowledgements",
                        page_of("warning_acknowledgements"),
                        len(acknowledgements), acks_total),
                    "acknowledgement_snapshot_history_total": (
                        history_total
                    ),
                    "acknowledgement_snapshot_history_included": len(
                        snapshot_history),
                    "acknowledgement_snapshot_history_truncated": (
                        history_total > len(snapshot_history)
                    ),
                    **_export_page_meta(
                        "acknowledgement_snapshot_history",
                        page_of(
                            "acknowledgement_snapshot_history"),
                        len(snapshot_history), history_total),
                    "acknowledgement_refill_slots": refill_slots,
                    "acknowledgement_refill_slots_total": (
                        slots_total
                    ),
                    "acknowledgement_refill_slots_included": len(
                        refill_slots),
                    "acknowledgement_refill_slots_truncated": (
                        slots_total > len(refill_slots)
                    ),
                    **_export_page_meta(
                        "acknowledgement_refill_slots",
                        page_of("acknowledgement_refill_slots"),
                        len(refill_slots), slots_total),
                }
            )
        # Key metadata only: hashes never leave the database.
        api_keys = [
            dict(row)
            for row in conn.execute(
                "SELECT name, key_prefix, created_at, last_used_at, revoked_at"
                " FROM api_keys WHERE user_id = ? ORDER BY id",
                (user_id,),
            )
        ]
        measurement_events, pilot_record, events_total = events.export(
            conn, user_id, limit=EXPORT_MAX_MEASUREMENT_EVENTS,
            offset=offset_of("measurement_events"),
            since=since, until=until,
        )
        au_clause, au_params = ranged("created_at")
        audit_total = conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE actor_user_id = ?" + au_clause,
            (user_id, *au_params),
        ).fetchone()[0]
        audit_log = []
        for row in conn.execute(
            "SELECT id, workspace_id, dataset_id, event_type,"
            " summary, metadata_json, created_at"
            " FROM audit_log WHERE actor_user_id = ?"
            + au_clause
            + " ORDER BY id DESC LIMIT ? OFFSET ?",
            (user_id, *au_params, EXPORT_MAX_AUDIT_EVENTS,
             offset_of("audit_log")),
        ):
            entry = dict(row)
            metadata = json.loads(entry.pop("metadata_json"))
            entry["metadata"] = {
                key: value
                for key, value in metadata.items()
                if isinstance(value, (int, float, bool))
                or value is None
            }
            audit_log.append(entry)
        # Support messages are the owner's own words; export them
        # with the same cap, paging, and range rules as other lists.
        # The table is created lazily by pilot.py, so a database
        # that never saw the support page exports an honest zero.
        sup_clause, sup_params = ranged("created_at")
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='support_messages'"
        ).fetchone():
            support_total = conn.execute(
                "SELECT COUNT(*) FROM support_messages"
                " WHERE user_id = ?" + sup_clause,
                (user_id, *sup_params),
            ).fetchone()[0]
            support_messages = [
                dict(row)
                for row in conn.execute(
                    "SELECT subject, body, created_at, handled_at, closed_at"
                    " FROM support_messages WHERE user_id = ?"
                    + sup_clause
                    + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    (user_id, *sup_params,
                     EXPORT_MAX_SUPPORT_MESSAGES,
                     offset_of("support_messages")),
                )
            ]
        else:
            support_total = 0
            support_messages = []
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='support_replies'"
        ).fetchone():
            reply_total = conn.execute(
                "SELECT COUNT(*) FROM support_replies r"
                " JOIN support_messages m ON m.id = r.message_id"
                " WHERE m.user_id = ?" + sup_clause.replace(
                    "created_at", "r.created_at"),
                (user_id, *sup_params),
            ).fetchone()[0]
            support_replies = [
                dict(row)
                for row in conn.execute(
                    "SELECT m.subject AS message_subject, r.author,"
                    " r.body, r.created_at, r.final, r.was_final"
                    " FROM support_replies r"
                    " JOIN support_messages m ON m.id = r.message_id"
                    " WHERE m.user_id = ?"
                    + sup_clause.replace("created_at", "r.created_at")
                    + " ORDER BY r.id DESC LIMIT ? OFFSET ?",
                    (user_id, *sup_params,
                     EXPORT_MAX_SUPPORT_MESSAGES,
                     offset_of("support_replies")),
                )
            ]
        else:
            reply_total = 0
            support_replies = []
        # Beta acceptance receipt (track DS): disclosed fields
        # only, never IP or user-agent hashes. Username-bound
        # so a reused account id exports nothing of the old
        # account. Table is lazy (pilot.py); absence is zero.
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='beta_acceptances'"
        ).fetchone():
            beta_acceptances = [
                {
                    "version": row["version"],
                    "accepted_at": row["accepted_at"],
                    "method": row["method"],
                    "terms_hash": row["terms_hash"],
                }
                for row in conn.execute(
                    "SELECT version, accepted_at, method,"
                    " terms_hash FROM beta_acceptances"
                    " WHERE user_id = ? AND username = ?"
                    " ORDER BY version",
                    (user_id, user["username"]),
                )
            ]
            beta_acceptances_status = (
                "recorded" if beta_acceptances
                else "none_recorded")
        else:
            beta_acceptances = []
            beta_acceptances_status = "unavailable"
    # Rollup: every list this file does not fully contain, nested
    # lists included, so completeness can be judged at the top
    # level without walking every dataset. A paged list counts as
    # truncated in any single file; has_more and the page fields
    # say how to retrieve the rest.
    truncation_summary = []

    def _rollup(name, included, total, dataset=None, run_id=None):
        if total > included:
            entry = {
                "list": name,
                "included": included,
                "total": total,
                "page": page_of(name) if name in EXPORT_PAGE_SIZES
                else None,
                "has_more": (
                    total > offset_of(name) + included
                    if name in EXPORT_PAGE_SIZES else False
                ),
                "next_page": (
                    page_of(name) + 1
                    if name in EXPORT_PAGE_SIZES
                    and total > offset_of(name) + included
                    else None
                ),
            }
            if dataset is not None:
                entry["dataset_id"] = dataset["id"]
                entry["dataset_name"] = dataset["name"]
            if run_id is not None:
                entry["run_id"] = run_id
            truncation_summary.append(entry)

    _rollup("datasets", len(datasets), datasets_total)
    _rollup("measurement_events", len(measurement_events),
            events_total)
    _rollup("audit_log", len(audit_log), audit_total)
    _rollup("support_messages", len(support_messages), support_total)
    _rollup("support_replies", len(support_replies), reply_total)
    for dataset in datasets:
        for name in (
            "contract_versions", "runs", "webhook_deliveries",
            "warning_acknowledgements",
            "acknowledgement_snapshot_history",
            "acknowledgement_refill_slots",
        ):
            _rollup(name, dataset[f"{name}_included"],
                    dataset[f"{name}_total"], dataset=dataset)
        for run in dataset["runs"]:
            _rollup("run_violations",
                    run["violations_included"],
                    run["violations_total"],
                    dataset=dataset, run_id=run["id"])
    summary_cap = 1000
    summary_omitted = max(
        0, len(truncation_summary) - summary_cap)
    return {
        "export_schema_version": 5,
        "export_dataset_id": dataset_id,
        "truncation_summary_scope": (
            "Lists inside the datasets and runs included in "
            "this file, plus the top-level lists. A dataset or "
            "run left out by paging is named by its parent "
            "list entry, not by each nested list. Totals count "
            "the requested date range only."
        ),
        "truncation_summary_truncated": bool(summary_omitted),
        "truncation_summary_omitted": summary_omitted,
        "export_range": {"since": since, "until": until},
        "export_pages": {
            name: page_of(name) for name in EXPORT_PAGE_SIZES
        },
        "export_page_sizes": dict(EXPORT_PAGE_SIZES),
        "truncation_summary": truncation_summary[:summary_cap],
        "any_truncated": bool(truncation_summary),
        "measurement_events": measurement_events,
        "measurement_events_total": events_total,
        "measurement_events_included": len(measurement_events),
        "measurement_events_truncated": events_total > len(measurement_events),
        **_export_page_meta(
            "measurement_events", page_of("measurement_events"),
            len(measurement_events), events_total),
        "audit_log": audit_log,
        "audit_log_total": audit_total,
        "audit_log_included": len(audit_log),
        "audit_log_truncated": audit_total > len(audit_log),
        **_export_page_meta(
            "audit_log", page_of("audit_log"),
            len(audit_log), audit_total),
        "audit_log_included_range": (
            {
                "oldest_included_at": audit_log[-1]["created_at"],
                "newest_included_at": audit_log[0]["created_at"],
            }
            if audit_log else None
        ),
        "support_messages": support_messages,
        "support_messages_total": support_total,
        "support_messages_included": len(support_messages),
        "support_messages_truncated": (
            support_total > len(support_messages)),
        **_export_page_meta(
            "support_messages", page_of("support_messages"),
            len(support_messages), support_total),
        "support_replies": support_replies,
        "support_replies_total": reply_total,
        "support_replies_included": len(support_replies),
        "support_replies_truncated": (
            reply_total > len(support_replies)),
        **_export_page_meta(
            "support_replies", page_of("support_replies"),
            len(support_replies), reply_total),
        "beta_acceptances": beta_acceptances,
        "beta_acceptances_status": beta_acceptances_status,
        "beta_acceptances_note": (
            "Acceptance version, time, method, and terms "
            "hash only. Hashed client address and hashed "
            "browser string recorded at acceptance are "
            "excluded from this export."),
        "pilot_record": pilot_record,
        "exported_at": _utc_now(),
        "account": dict(user),
        "workspace": dict(workspace) if workspace else None,
        "api_keys": api_keys,
        "datasets": datasets,
        "datasets_total": datasets_total,
        "datasets_included": len(datasets),
        "datasets_truncated": datasets_total > len(datasets),
        **_export_page_meta(
            "datasets", page_of("datasets"),
            len(datasets), datasets_total),
    }

def delete_account(db_path, user_id) -> bool:
    """Remove the user and everything they own in one transaction. Prior
    audit rows keep their IDs but lose the actor link."""
    with _connect(db_path) as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
            return False
        dataset_ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM datasets WHERE user_id = ? OR workspace_id IN"
                " (SELECT id FROM workspaces WHERE owner_user_id = ?)",
                (user_id, user_id),
            )
        ]
        for dataset_id in dataset_ids:
            _delete_dataset_rows(conn, dataset_id)
        # API keys and ingest replays are account-scoped: a deleted
        # account's keys must never authenticate again, even if the
        # numeric user id is later reused.
        conn.execute("DELETE FROM api_keys WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM ingest_idempotency WHERE user_id = ?", (user_id,))
        conn.execute(
            "DELETE FROM builder_create_tokens WHERE user_id = ?",
            (user_id,),
        )
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='create_token_invalid_attempts'"
        ).fetchone():
            conn.execute(
                "DELETE FROM create_token_invalid_attempts"
                " WHERE user_id = ?",
                (user_id,),
            )
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        # Step-up failure rows go with the account (track
        # BY), so a reused numeric id inherits no lock.
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='ops_reauth_failures'"
        ).fetchone():
            conn.execute(
                "DELETE FROM ops_reauth_failures"
                " WHERE user_id = ?",
                (user_id,),
            )
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='support_messages'"
        ).fetchone():
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_replies'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_replies WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            # Operator notes are about the account too: they go
            # with it, even though the user never saw them.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_notes'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_notes WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_events'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_events WHERE message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id,),
                )
            # Parked unsent operator drafts go with the
            # conversation, and with the operator account.
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='support_drafts'"
            ).fetchone():
                conn.execute(
                    "DELETE FROM support_drafts"
                    " WHERE operator_user_id = ?"
                    " OR message_id IN"
                    " (SELECT id FROM support_messages"
                    " WHERE user_id = ?)",
                    (user_id, user_id),
                )
            conn.execute(
                "DELETE FROM support_messages WHERE user_id = ?", (user_id,)
            )
        conn.execute(
            "DELETE FROM workspace_members WHERE user_id = ? OR workspace_id IN"
            " (SELECT id FROM workspaces WHERE owner_user_id = ?)",
            (user_id, user_id),
        )
        conn.execute("DELETE FROM workspaces WHERE owner_user_id = ?", (user_id,))
        conn.execute(
            "UPDATE audit_log SET actor_user_id = NULL WHERE actor_user_id = ?",
            (user_id,),
        )
        events.anonymize_account(conn, user_id)
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        _audit(
            conn,
            "account_deleted",
            "Account deleted",
            datasets_deleted=len(dataset_ids),
        )
        return True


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
            "quota_datasets": MAX_DATASETS_PER_ACCOUNT,
            "quota_runs": MAX_RUNS_PER_ACCOUNT,
            "quota_source_bytes": MAX_SOURCE_BYTES_PER_ACCOUNT,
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


def purge_run_sources(
    db_path, user_id, *, now=None, max_bytes=MAX_RUN_SOURCE_BYTES_PER_ACCOUNT
):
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


# --- Email plumbing: optional address, verification, reset (track D) ---
#
# The address is optional and unverified until the owner proves control
# through a hashed, single-use, 30-minute token. Verification is
# value-locked: only password reset by email, email alerts, and any
# future email-in require it; nothing else is gated. Sending itself
# lives in mailer.py and stays off until a real transport is configured.

EMAIL_TOKEN_TTL_SECONDS = 30 * 60
EMAIL_TOKEN_MAX_PER_HOUR = 5


def _init_email(conn):
    _add_column_if_missing(conn, "users", "email", "TEXT")
    _add_column_if_missing(conn, "users", "email_verified_at", "TEXT")
    _add_column_if_missing(
        conn, "dataset_settings", "email_alerts", "INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(conn, "alerts", "email_claimed_at", "TEXT")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS email_tokens (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            purpose TEXT NOT NULL,
            email TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_email_tokens_user_purpose
            ON email_tokens (user_id, purpose, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email
            ON users (email) WHERE email IS NOT NULL;
        """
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


# --- Webhook delivery log (track J) ---
#
# One row per webhook delivery attempt outcome so the owner can see
# whether alerts actually arrived. The log never stores the webhook
# URL or the payload body: dataset, alert id (or test flag), outcome,
# HTTP status or error class, attempt count, timestamp. Bounded:
# newest WEBHOOK_LOG_KEEP_PER_DATASET rows per dataset and nothing
# older than WEBHOOK_LOG_MAX_AGE_DAYS, pruned on every insert.

WEBHOOK_LOG_KEEP_PER_DATASET = 50
WEBHOOK_LOG_MAX_AGE_DAYS = 90

# Exact daily counters (track CK). The delivery log keeps only the
# newest 50 rows per dataset, so counts read from it undercount a
# busy dataset. These counters increment in the same transaction
# that logs each outcome, one row per dataset, UTC day, and kind:
# a drop reason below, or attempted_failed for an alert that was
# sent and failed. Test sends never count. Counters are kept for
# 90 days and deleted with the dataset. Counting starts when the
# counter tables first appear in a database; drops from before
# that day are not in the counters, and the dataset page says so
# while the counting start is inside the shown window.
WEBHOOK_COUNTER_RETENTION_DAYS = 90
WEBHOOK_ATTEMPTED_FAILED = "attempted_failed"
# Recovery test (half-open probe) outcomes (track CP):
# counted beside attempted_failed, never instead of it,
# so a failed probe is in both totals and the page
# wording says so.
WEBHOOK_PROBE_DELIVERED = "probe_delivered"
WEBHOOK_PROBE_FAILED = "probe_failed"

# Stop reasons recorded with zero attempts: the alert was
# dropped before any network send, not attempted and failed.
WEBHOOK_DROP_REASONS = (
    "circuit_open",
    "circuit_probe",
    "dataset_capped",
    "host_capped",
    "global_capped",
    "queue_full",
)


def _counter_cutoff_day(today=None):
    today = today or timeutil.utc_now().date()
    return (
        today - timedelta(days=WEBHOOK_COUNTER_RETENTION_DAYS)
    ).isoformat()


def _init_webhook_log(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS webhook_deliveries (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            alert_id INTEGER,
            is_test INTEGER NOT NULL DEFAULT 0,
            is_probe INTEGER NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL,
            http_status INTEGER,
            error_type TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_dataset
            ON webhook_deliveries (dataset_id, id);
        CREATE TABLE IF NOT EXISTS webhook_delivery_counters (
            dataset_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            kind TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (dataset_id, day, kind)
        );
        CREATE TABLE IF NOT EXISTS webhook_counter_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            counting_since TEXT NOT NULL
        );
        """
    )
    # Pre-probe-label table (track CP): existing rows
    # were not marked, so they read as plain alerts.
    _add_column_if_missing(
        conn, "webhook_deliveries", "is_probe",
        "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "INSERT OR IGNORE INTO webhook_counter_meta"
        " (id, counting_since) VALUES (1, ?)",
        (timeutil.utc_now().date().isoformat(),),
    )
    conn.execute(
        "DELETE FROM webhook_delivery_counters WHERE day < ?",
        (_counter_cutoff_day(),),
    )


def _init_user_timezone(conn):
    # Owner timezone (track CK): an IANA name such as
    # America/Los_Angeles, or NULL for UTC-only display.
    _add_column_if_missing(conn, "users", "timezone", "TEXT")


def valid_timezone_name(name):
    """True for a real IANA timezone name, checked with zoneinfo."""
    if not name or len(name) > 64:
        return False
    from zoneinfo import available_timezones

    return name in available_timezones()


def set_user_timezone(db_path, user_id, name):
    """Set or clear (name=None or blank) the owner's timezone.

    Raises ValueError for a name zoneinfo does not know, so a
    typo is reported instead of silently showing UTC.
    """
    name = (name or "").strip() or None
    if name is not None and not valid_timezone_name(name):
        raise ValueError("unknown timezone")
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET timezone = ? WHERE id = ?",
            (name, user_id),
        )
    return name


def format_timestamp_in_timezone(iso_utc, name):
    """'YYYY-MM-DD HH:MM' for an ISO UTC time in the named zone.

    Returns None when the zone is unset or unknown, so callers
    fall back to stating UTC.
    """
    if not iso_utc or not valid_timezone_name(name or ""):
        return None
    from zoneinfo import ZoneInfo

    try:
        moment = datetime.fromisoformat(iso_utc)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(name)).strftime(
        "%Y-%m-%d %H:%M")


def _counter_kinds(is_test, outcome, error_type, attempts,
                   is_probe=False):
    """Counter kinds for one logged outcome (possibly none).

    A failed recovery test counts as probe_failed and as
    attempted_failed: it was sent and failed, and it was
    the probe. Test sends never count.
    """
    if is_test:
        return []
    kinds = []
    if is_probe and attempts and attempts > 0:
        kinds.append(
            WEBHOOK_PROBE_DELIVERED
            if outcome == "delivered"
            else WEBHOOK_PROBE_FAILED)
    if outcome != "failed":
        return kinds
    if attempts and attempts > 0:
        kinds.append(WEBHOOK_ATTEMPTED_FAILED)
    elif error_type in WEBHOOK_DROP_REASONS:
        kinds.append(error_type)
    return kinds


def record_webhook_delivery(
    db_path, dataset_id, alert_id, is_test, outcome,
    http_status=None, error_type=None, attempts=0,
    is_probe=False,
):
    """Append one delivery outcome and prune the log. Never raises into
    the alert path: callers treat logging as best-effort."""
    now = _utc_now()
    cutoff = (
        timeutil.utc_now() - timedelta(days=WEBHOOK_LOG_MAX_AGE_DAYS)
    ).isoformat()
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO webhook_deliveries (dataset_id, alert_id, is_test,"
            " is_probe, outcome, http_status, error_type, attempts,"
            " created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                alert_id,
                1 if is_test else 0,
                1 if is_probe else 0,
                outcome,
                http_status,
                error_type,
                attempts,
                now,
            ),
        )
        conn.execute(
            "DELETE FROM webhook_deliveries WHERE dataset_id = ?"
            " AND created_at < ?",
            (dataset_id, cutoff),
        )
        conn.execute(
            "DELETE FROM webhook_deliveries WHERE dataset_id = ? AND id NOT IN"
            " (SELECT id FROM webhook_deliveries WHERE dataset_id = ?"
            "  ORDER BY id DESC LIMIT ?)",
            (dataset_id, dataset_id, WEBHOOK_LOG_KEEP_PER_DATASET),
        )
        # Exact counter, same transaction as the log row, so a
        # drop or attempted failure is counted even after its
        # log row is pruned past the newest 50 (track CK).
        for kind in _counter_kinds(
                is_test, outcome, error_type, attempts,
                is_probe=is_probe):
            conn.execute(
                "INSERT INTO webhook_delivery_counters"
                " (dataset_id, day, kind, count) VALUES (?, ?, ?, 1)"
                " ON CONFLICT(dataset_id, day, kind)"
                " DO UPDATE SET count = count + 1",
                (dataset_id, now[:10], kind),
            )
        conn.execute(
            "DELETE FROM webhook_delivery_counters"
            " WHERE dataset_id = ? AND day < ?",
            (dataset_id, _counter_cutoff_day()),
        )


def list_webhook_deliveries(db_path, dataset_id, limit=10):
    """Newest first delivery outcomes for the dataset page."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, alert_id, is_test, is_probe, outcome,"
            " http_status, error_type,"
            " attempts, created_at FROM webhook_deliveries"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT ?",
            (dataset_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def webhook_delivery_summary(db_path, dataset_id, days=7):
    """Exact dropped and attempted-failed counts for the window.

    The window is the last `days` UTC calendar days, today
    included, summed from the daily counters, so the counts stay
    exact no matter how far the 50-row delivery log has rolled.
    Returns {"dropped": {reason: count}, "attempted_failed": int,
    "window_start": "YYYY-MM-DD", "counting_since": "YYYY-MM-DD"
    or None}. Drops before counting_since are not in the
    counters; callers disclose that while it falls inside the
    window. Test sends and delivered alerts never count, and
    attempted failures are never part of the dropped total.
    """
    today = timeutil.utc_now().date()
    window_start = today - timedelta(days=max(days, 1) - 1)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT kind, SUM(count) AS n"
            " FROM webhook_delivery_counters"
            " WHERE dataset_id = ? AND day >= ? AND day <= ?"
            " GROUP BY kind",
            (dataset_id, window_start.isoformat(),
             today.isoformat()),
        ).fetchall()
        meta = conn.execute(
            "SELECT counting_since FROM webhook_counter_meta"
            " WHERE id = 1"
        ).fetchone()
    dropped = {}
    attempted_failed = 0
    probe_delivered = 0
    probe_failed = 0
    for row in rows:
        if row["kind"] == WEBHOOK_ATTEMPTED_FAILED:
            attempted_failed = row["n"]
        elif row["kind"] == WEBHOOK_PROBE_DELIVERED:
            probe_delivered = row["n"]
        elif row["kind"] == WEBHOOK_PROBE_FAILED:
            probe_failed = row["n"]
        elif row["kind"] in WEBHOOK_DROP_REASONS:
            dropped[row["kind"]] = row["n"]
    return {
        "dropped": dropped,
        "attempted_failed": attempted_failed,
        "probe_delivered": probe_delivered,
        "probe_failed": probe_failed,
        "window_start": window_start.isoformat(),
        "counting_since": meta["counting_since"] if meta else None,
    }


def webhook_dropped_counts(db_path, dataset_id, days=7):
    """Dropped alert counts by stop reason over the last days.

    Exact daily-counter totals (track CK); see
    webhook_delivery_summary for the window definition.
    """
    return webhook_delivery_summary(
        db_path, dataset_id, days=days)["dropped"]


def get_user_by_email(db_path, email):
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, created_at, session_version,"
            " session_epoch, measurement_source, is_admin, email,"
            " email_verified_at, timezone FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        return dict(row) if row else None


def set_user_email(db_path, user_id, email) -> None:
    """Set, change, or clear (email=None) the account address.

    Any change resets verification and invalidates outstanding tokens,
    so a token mailed to the old address can never verify or reset
    against the new one. Raises ValueError when another account holds
    the address.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if email and conn.execute(
            "SELECT 1 FROM users WHERE email = ? AND id != ?", (email, user_id)
        ).fetchone():
            raise ValueError("email already in use")
        conn.execute(
            "UPDATE users SET email = ?, email_verified_at = NULL WHERE id = ?",
            (email, user_id),
        )
        conn.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
        _audit(
            conn,
            "account_email_changed",
            "Account email changed",
            user_id,
            email_set=bool(email),
        )


def create_email_token(db_path, user_id, purpose, email, raw_token, now=None) -> bool:
    """Store a hashed single-use token. Returns False when the per-user,
    per-purpose hourly cap is hit, so token mail cannot be used to spam
    an inbox. Issuing a token invalidates earlier unused ones for the
    same purpose, so only the newest link works."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM email_tokens WHERE expires_at <= ?"
            " OR (used_at IS NOT NULL AND used_at <= ?)",
            (
                (now - timedelta(days=1)).isoformat(),
                (now - timedelta(days=1)).isoformat(),
            ),
        )
        recent = conn.execute(
            "SELECT COUNT(*) FROM email_tokens WHERE user_id = ?"
            " AND purpose = ? AND created_at > ?",
            (user_id, purpose, (now - timedelta(hours=1)).isoformat()),
        ).fetchone()[0]
        if recent >= EMAIL_TOKEN_MAX_PER_HOUR:
            return False
        conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE user_id = ?"
            " AND purpose = ? AND used_at IS NULL",
            (now.isoformat(), user_id, purpose),
        )
        conn.execute(
            "INSERT INTO email_tokens (user_id, purpose, email, token_hash,"
            " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                purpose,
                email,
                _token_key(raw_token),
                now.isoformat(),
                (now + timedelta(seconds=EMAIL_TOKEN_TTL_SECONDS)).isoformat(),
            ),
        )
        return True


def peek_email_token(db_path, raw_token, purpose, now=None):
    """The live token row for display, without consuming it. Link
    scanners that prefetch GET requests must not burn the token; only
    the confirming POST consumes it."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, user_id, purpose, email, expires_at FROM email_tokens"
            " WHERE token_hash = ? AND purpose = ? AND used_at IS NULL"
            " AND expires_at > ?",
            (_token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def consume_email_token(db_path, raw_token, purpose, now=None):
    """Atomically mark the token used and return its row, or None when
    it is unknown, expired, already used, or for another purpose."""
    now = now or timeutil.utc_now()
    with _connect(db_path) as conn:
        row = conn.execute(
            "UPDATE email_tokens SET used_at = ? WHERE token_hash = ?"
            " AND purpose = ? AND used_at IS NULL AND expires_at > ?"
            " RETURNING id, user_id, purpose, email",
            (now.isoformat(), _token_key(raw_token), purpose, now.isoformat()),
        ).fetchone()
        return dict(row) if row else None


def invalidate_email_tokens(db_path, user_id, purpose=None) -> None:
    with _connect(db_path) as conn:
        if purpose:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ? AND purpose = ?",
                (user_id, purpose),
            )
        else:
            conn.execute(
                "DELETE FROM email_tokens WHERE user_id = ?", (user_id,)
            )


def mark_email_verified(db_path, user_id, email) -> bool:
    """Verify only if the address is still the one the token was mailed
    to. Returns False when the address changed in the meantime."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE users SET email_verified_at = ? WHERE id = ? AND email = ?",
            (_utc_now(), user_id, email),
        )
        if cur.rowcount:
            _audit(conn, "account_email_verified", "Account email verified", user_id)
        return cur.rowcount > 0


def claim_alert_email(db_path, alert_id) -> bool:
    """Claim the one email attempt for an alert. Exactly one caller
    wins, so re-dispatch can never send a duplicate; a failed send is
    best effort and is not retried, matching webhook delivery."""
    if not alert_id:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE alerts SET email_claimed_at = ?"
            " WHERE id = ? AND email_claimed_at IS NULL",
            (_utc_now(), alert_id),
        )
        return cur.rowcount > 0


def release_alert_email(db_path, alert_id) -> None:
    """Undo a claim when the send never got queued, so a later dispatch
    can retry instead of the alert losing its one attempt to a full
    queue."""
    if not alert_id:
        return
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE alerts SET email_claimed_at = NULL WHERE id = ?",
            (alert_id,),
        )


def get_alert_email_target(db_path, dataset_id):
    """The verified owner address for email alerts, or None unless the
    dataset opted in and the owner verified an address."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT u.email FROM datasets d"
            " JOIN users u ON u.id = d.user_id"
            " JOIN dataset_settings s ON s.dataset_id = d.id"
            " WHERE d.id = ? AND s.email_alerts = 1"
            " AND u.email IS NOT NULL AND u.email_verified_at IS NOT NULL",
            (dataset_id,),
        ).fetchone()
        return row["email"] if row else None


# --- Dataset tags (track M) ---
#
# Short owner labels for organizing datasets (one per client file is
# the agency pattern). Tags are normalized to a URL-safe form so the
# dashboard filter can carry them in the query string: casefolded,
# spaces and underscores become hyphens, only [a-z0-9-] survives.
# Bounded: at most MAX_TAGS_PER_DATASET per dataset, each at most
# MAX_TAG_LENGTH characters. Tags are owner metadata only: they never
# appear on share pages, and they delete with the dataset (and so
# with the account). The fictional sample dataset cannot be tagged.

MAX_TAGS_PER_DATASET = 10
MAX_TAG_LENGTH = 32


def _init_tags(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dataset_tags (
            dataset_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (dataset_id, tag)
        );
        CREATE INDEX IF NOT EXISTS idx_dataset_tags_tag
            ON dataset_tags (tag, dataset_id);
        """
    )


def normalize_tag(raw):
    """Canonical tag form, or None when the input cannot be a tag.

    " Acme Corp " -> "acme-corp"; "Q1_2026" -> "q1-2026". Anything
    outside [a-z0-9-] after normalization, an empty result, a leading
    hyphen, or over MAX_TAG_LENGTH characters is invalid.
    """
    if not isinstance(raw, str):
        return None
    tag = unicodedata.normalize("NFKC", raw).strip().casefold()
    tag = tag.replace("_", "-")
    tag = "-".join(tag.split())
    while "--" in tag:
        tag = tag.replace("--", "-")
    tag = tag.strip("-")
    if not tag or len(tag) > MAX_TAG_LENGTH:
        return None
    if not tag[0].isascii() or not tag[0].isalnum():
        return None
    if any(not (ch.isascii() and (ch.isalnum() or ch == "-")) for ch in tag):
        return None
    return tag


def list_dataset_tags(db_path, dataset_id):
    with _connect(db_path) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?"
                " ORDER BY tag",
                (dataset_id,),
            )
        ]


def add_dataset_tags(db_path, dataset_id, user_id, raw_tags):
    """Add tags atomically. Returns (tags, error).

    raw_tags is a list of unnormalized strings. Every tag is validated
    before anything is written: one invalid tag or a result over
    MAX_TAGS_PER_DATASET adds nothing and returns a plain error.
    Adding a tag the dataset already has is a no-op. Returns
    (None, None) when the dataset is not the caller's.
    """
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, None
        if _is_sample_contract_json(row["contract_json"]):
            return None, "The sample dataset cannot be tagged."
        normalized = []
        for raw in raw_tags:
            if isinstance(raw, str) and not raw.strip():
                continue
            tag = normalize_tag(raw)
            if tag is None:
                return None, (
                    "Tags use letters, numbers, and hyphens, up to "
                    f"{MAX_TAG_LENGTH} characters each. "
                    f"Check: {str(raw).strip()[:40]!r}"
                )
            if tag not in normalized:
                normalized.append(tag)
        if not normalized:
            return None, "Enter at least one tag."
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?",
                (dataset_id,),
            )
        }
        if len(existing | set(normalized)) > MAX_TAGS_PER_DATASET:
            return None, (
                f"A dataset can have at most {MAX_TAGS_PER_DATASET} tags."
            )
        now = _utc_now()
        for tag in normalized:
            conn.execute(
                "INSERT OR IGNORE INTO dataset_tags"
                " (dataset_id, tag, created_at) VALUES (?, ?, ?)",
                (dataset_id, tag, now),
            )
        return sorted(existing | set(normalized)), None


def remove_dataset_tag(db_path, dataset_id, user_id, raw_tag) -> bool:
    """Owner only. True when a tag row was removed."""
    tag = normalize_tag(raw_tag)
    if tag is None:
        return False
    with _connect(db_path) as conn:
        if _owned_dataset(conn, dataset_id, user_id) is None:
            return False
        cur = conn.execute(
            "DELETE FROM dataset_tags WHERE dataset_id = ? AND tag = ?",
            (dataset_id, tag),
        )
        return cur.rowcount > 0
