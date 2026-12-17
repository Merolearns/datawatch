"""Database initialization and migrations (track FQ).

Extracted verbatim from store.py; store re-exports every moved
name here so existing callers are unchanged. Patch store_init
for internal calls. The logger keeps the historical store name.
"""

import logging
import sqlite3

import acks as _acks_module
import datasets as _datasets_module
import dbconn
import events
import group_rename as _group_rename_module
import timeutil
import users_settings as _users_settings_module
import webhook_email_tags as _webhook_email_tags_module

_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso
_add_column_if_missing = dbconn.add_column_if_missing
_init_warning_acknowledgements = _acks_module._init_warning_acknowledgements
_init_group_rename_lifecycle = _group_rename_module._init_group_rename_lifecycle
_init_email = _webhook_email_tags_module._init_email
_init_webhook_log = _webhook_email_tags_module._init_webhook_log
_init_user_timezone = _webhook_email_tags_module._init_user_timezone
_init_tags = _webhook_email_tags_module._init_tags
_personal_workspace_id = _datasets_module._personal_workspace_id
normalize_identity = _users_settings_module.normalize_identity
source_url_host = _users_settings_module.source_url_host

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
