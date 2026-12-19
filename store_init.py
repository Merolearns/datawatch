"""Database initialization and migrations (track FQ).

Extracted verbatim from store.py; store re-exports every moved
name here so existing callers are unchanged. Patch store_init
for internal calls. The logger keeps the historical store name.
"""

import logging
import sqlite3

import acks as _acks_module
import dbconn
import events
import group_rename as _group_rename_module
import recurring_schema as _recurring_schema_module
import trust_migration as _trust_migration_module
import users_settings as _users_settings_module
import webhook_email_tags as _webhook_email_tags_module

_connect = dbconn.connect
_add_column_if_missing = dbconn.add_column_if_missing
_init_warning_acknowledgements = _acks_module._init_warning_acknowledgements
_init_group_rename_lifecycle = _group_rename_module._init_group_rename_lifecycle
_init_email = _webhook_email_tags_module._init_email
_init_webhook_log = _webhook_email_tags_module._init_webhook_log
_init_user_timezone = _webhook_email_tags_module._init_user_timezone
_init_tags = _webhook_email_tags_module._init_tags
_migrate_trust = _trust_migration_module._migrate_trust
normalize_identity = _users_settings_module.normalize_identity
from store_init_usernames import (
    _normalize_existing_usernames,
)
_init_recurring = _recurring_schema_module._init_recurring
SOURCE_HEADER_NAMES = _recurring_schema_module.SOURCE_HEADER_NAMES
SOURCE_HEADER_VALUE_MAX = _recurring_schema_module.SOURCE_HEADER_VALUE_MAX
_init_fetch_auth = _recurring_schema_module._init_fetch_auth

log = logging.getLogger("store")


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
