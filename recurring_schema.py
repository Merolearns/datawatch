"""Recurring-delivery schema initialization (track HX).

Extracted verbatim from store_init.py; store_init re-exports every
moved name here so existing callers are unchanged. Patch
recurring_schema for internal calls.
"""

import dbconn
import users_settings as _users_settings_module

_add_column_if_missing = dbconn.add_column_if_missing
source_url_host = _users_settings_module.source_url_host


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
