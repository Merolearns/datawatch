import base64
import hashlib
import hmac
import json
import math
import statistics
import logging
import os
import secrets
import time
import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from urllib.parse import urlsplit

import engine
import events


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
# Orphan refill slots (no acknowledgement rows left for the rule
# identity) expire after this many days without an update.
REFILL_SLOT_ORPHAN_DAYS = 180


class QuotaExceeded(ValueError):
    """A per-account aggregate quota blocks new growth. Existing data is
    untouched; the message tells the user how to get back under quota."""


def _connect(db_path):
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    # Per-connection settings. WAL journal mode is a persistent property
    # of the database file and is set once in init_db; these three are
    # per-connection and must be applied on every connect. busy_timeout
    # lets a writer wait out the scheduler instead of failing instantly
    # with "database is locked" in the single-worker deployment.
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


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


def _audit(
    conn,
    event_type,
    summary,
    actor_user_id=None,
    workspace_id=None,
    dataset_id=None,
    **metadata,
):
    # Callers pass IDs, version numbers, counts, and booleans only: never
    # names, filenames, patterns, values, or credentials.
    conn.execute(
        "INSERT INTO audit_log (actor_user_id, workspace_id, dataset_id, event_type,"
        " summary, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            actor_user_id,
            workspace_id,
            dataset_id,
            event_type,
            summary,
            json.dumps(metadata, sort_keys=True),
            _utc_now(),
        ),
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


def _add_column_if_missing(conn, table, column, ddl):
    cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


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


def _is_sample_contract(contract):
    return isinstance(contract, dict) and contract.get("sample") is True


def _is_sample_contract_json(contract_json):
    try:
        return _is_sample_contract(json.loads(contract_json))
    except (TypeError, ValueError):
        return False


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


CREATE_TOKEN_MAX_AGE = 7 * 24 * 3600
INVALID_CREATE_TOKEN_LIMIT = 10
INVALID_CREATE_TOKEN_WINDOW = 900

# Secret rotation (track BJ): every new token signature and
# claim fingerprint carries a key id, so the operator can
# rotate DATAWATCH_SECRET by moving the old value to
# DATAWATCH_SECRET_PREVIOUS for one rotation window. New
# tokens and claims always use the current key; verification
# also accepts the previous key, so an identical retry after
# rotation still replays instead of reading as an edited
# mismatch. Key ids are operator labels, never derived from
# the secret value.
DEFAULT_KEY_ID = "current"
DEFAULT_PREVIOUS_KEY_ID = "previous"

# Legacy unkeyed fingerprints (pre-track-BI claims) stop
# being accepted on this date. Keyed fingerprints shipped
# 2026-12-14 and claims live seven days, so every legacy
# claim has aged out long before; the fixed date only bounds
# how long the acceptance code path stays live. After the
# sunset an identical retry of a legacy claim reads as a
# mismatch (409, nothing created), never a silent duplicate.
LEGACY_FINGERPRINT_SUNSET = datetime(
    2027, 1, 14, tzinfo=timezone.utc)

# Pre-key-id three-part create tokens (issued before track
# BJ) stop verifying on the same date. Every token issued
# since carries a key id and tokens live seven days, so no
# legitimate three-part token can still be live then; the
# fixed date only bounds how long the acceptance code path
# stays live. After the sunset a three-part token is
# treated as no token: the create runs without duplicate
# protection and never binds, same as an unsigned form.
LEGACY_TOKEN_SUNSET = LEGACY_FINGERPRINT_SUNSET


def valid_key_id_format(key_id):
    """True when a configured key id is a usable label:
    1 to 32 letters, digits, dashes, or underscores. The id
    travels inside tokens and fingerprints, so anything
    else (spaces, dots, empty) would corrupt parsing or
    silently fall back to a default label that matches no
    issued token."""
    return isinstance(key_id, str) \
        and 1 <= len(key_id) <= 32 \
        and all(c.isalnum() or c in "-_" for c in key_id)


PREVIOUS_SECRET_WARN_DAYS = 7
PREVIOUS_SECRET_REFUSE_DAYS = 14

# Track BR: first-sighting rows for secrets no longer
# configured are purged after this many days, so the table
# does not keep a hash of every secret ever rotated. An
# override with no expiry escalates on the ops page once
# the previous secret has been around this long.
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = 90
PREVIOUS_OVERRIDE_ESCALATION_DAYS = 30


def parse_previous_since(text):
    """Date the previous secret was configured, as an aware
    UTC datetime at midnight, or None when unset or not a
    plain YYYY-MM-DD date. Blank means unset, matching the
    key id convention for deploy templates."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def previous_secret_age_days(since_text, now=None):
    """Whole days since the previous secret was configured,
    or None when no valid date is recorded. Negative when
    the recorded date is in the future."""
    since = parse_previous_since(since_text)
    if since is None:
        return None
    now = now or datetime.now(timezone.utc)
    return (now.date() - since.date()).days


# Track BP: when no rotation date is recorded, the first
# sighting of the previous secret is stored and gives the
# operator this many days to record the date before the
# ops page treats the previous secret as overdue. The
# fourteen-day live cutoff below also runs from that first
# sighting, so omitting the date cannot keep an old secret
# verifying forever.
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = 7


def previous_override_effective(override, override_until="",
                                now=None):
    """True when the retirement override currently applies.
    An override may carry an expiry date (track BP): past
    that date the refusal and the live cutoff return, so a
    forgotten override cannot hold the window open forever.
    An unparseable expiry date is not effective; startup
    refuses on it in previous_secret_guard."""
    if not override:
        return False
    text = (override_until or "").strip()
    if not text:
        return True
    until = parse_previous_since(text)
    if until is None:
        return False
    moment = now or datetime.now(timezone.utc)
    return moment.date() <= until.date()


def previous_secret_verification_allowed(
        previous_secret, since_text="", override=False,
        override_until="", first_seen_text="", now=None):
    """True when the previous secret may still verify tokens
    and fingerprints right now (track BP live check). The
    startup guard only runs at boot, so a long-running
    process would otherwise keep an old secret verifying
    past the fourteen-day limit until the next restart.
    Age runs from the recorded rotation date, or from the
    stored first sighting when no date was recorded. With
    no basis date at all the secret still verifies; the
    sighting is recorded on first use and starts the clock.
    The current secret is never affected."""
    if not previous_secret:
        return False
    ages = [
        age for age in (
            previous_secret_age_days(since_text, now=now),
            previous_secret_age_days(
                first_seen_text, now=now))
        if age is not None]
    if not ages:
        return True
    # Earliest credible date wins: recording a rotation
    # date after the first sighting cannot extend the
    # window past fourteen days from that sighting.
    age = max(ages)
    if age <= PREVIOUS_SECRET_REFUSE_DAYS:
        return True
    return previous_override_effective(
        override, override_until, now=now)


def _previous_secret_hash(previous_secret):
    return hashlib.sha256(
        str(previous_secret).encode(
            "utf-8", "surrogatepass")).hexdigest()


def _ensure_sighting_tables(conn):
    """Sighting and alert-claim tables, with columns added
    by later tracks migrated in place."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_sightings ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, first_seen TEXT NOT NULL, "
        "last_seen TEXT NOT NULL DEFAULT '')")
    columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(previous_secret_sightings)")]
    if "last_seen" not in columns:
        conn.execute(
            "ALTER TABLE previous_secret_sightings "
            "ADD COLUMN last_seen TEXT NOT NULL "
            "DEFAULT ''")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_alerts ("
        "secret_hash TEXT NOT NULL, "
        "alert_date TEXT NOT NULL, "
        "sent INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (secret_hash, alert_date))")
    # Track BT: alert snoozes and rotation-date
    # corrections, keyed by secret hash like sightings.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_alert_snoozes ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, snoozed_until TEXT NOT NULL, "
        "created_at TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "previous_secret_since_corrections ("
        "secret_hash TEXT PRIMARY KEY, "
        "key_id TEXT, corrected_since TEXT NOT NULL, "
        "reason TEXT NOT NULL, "
        "actor_user_id INTEGER, "
        "created_at TEXT NOT NULL)")
    # Track BX: step-up re-auth failures persist in
    # the database so a restart cannot reset the limit.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS "
        "ops_reauth_failures ("
        "user_id INTEGER NOT NULL, "
        "failed_at REAL NOT NULL)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ops_reauth_failures_user_time "
        "ON ops_reauth_failures (user_id, failed_at)")
    # Track BY: hashed client address per failure, so
    # spraying many admins from one address, or many
    # addresses at once, hits its own cap. Hash only,
    # same keying as the login throttle.
    reauth_columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(ops_reauth_failures)")]
    if "ip_key" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN ip_key TEXT NOT NULL DEFAULT ''")
    # Track CA: reserved attempt rows carry a short
    # lease, and a success clears only the admin scope
    # while address and global history stays counted.
    if "reserved" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN reserved INTEGER NOT NULL "
            "DEFAULT 0")
    if "admin_cleared" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN admin_cleared INTEGER NOT NULL "
            "DEFAULT 0")
    # Track CC: expired reservations are kept as cycle
    # history so repeated reserve-and-expire cycles count
    # toward the admin cap past a free threshold, and a
    # heartbeat can extend a live reservation lease only
    # within a bounded total from when it was reserved.
    if "cycle" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN cycle INTEGER NOT NULL "
            "DEFAULT 0")
    if "admin_only" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN admin_only INTEGER NOT NULL "
            "DEFAULT 0")
    if "reserved_since" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN reserved_since REAL NOT NULL "
            "DEFAULT 0")
    # Track DC: step-up checks for webhook signing
    # changes share this limiter machinery but not
    # the ops pool, so signing failures cannot lock
    # admin ops actions and the reverse.
    if "pool" not in reauth_columns:
        conn.execute(
            "ALTER TABLE ops_reauth_failures "
            "ADD COLUMN pool TEXT NOT NULL "
            "DEFAULT 'ops'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ops_reauth_failures_ip_time "
        "ON ops_reauth_failures (ip_key, failed_at)")
    columns = [row[1] for row in conn.execute(
        "PRAGMA table_info(previous_secret_alerts)")]
    if "sent" not in columns:
        # Claims from before the pending/sent split were
        # burned at claim time, so they count as sent.
        conn.execute(
            "ALTER TABLE previous_secret_alerts "
            "ADD COLUMN sent INTEGER NOT NULL DEFAULT 1")


def record_previous_secret_sighting(
        db_path, previous_secret, previous_key_id=None,
        now=None):
    """First-seen date (YYYY-MM-DD) for this previous
    secret, recording today on first sighting. Only a hash
    of the secret is stored, keyed with its label, so a
    different previous secret in a later rotation starts a
    fresh clock. Returns "" when no previous secret."""
    if not previous_secret:
        return ""
    moment = now or datetime.now(timezone.utc)
    today = moment.date().isoformat()
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # First sighting never moves; last_seen tracks the
        # latest day this secret was configured, so the
        # retention purge runs from last configuration,
        # not first sighting (track BR review: purging on
        # first-sighting age would reset the clock of a
        # secret restored after a rollback).
        conn.execute(
            "INSERT INTO previous_secret_sightings "
            "(secret_hash, key_id, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "last_seen = excluded.last_seen",
            (digest, previous_key_id or "", today, today))
        row = conn.execute(
            "SELECT first_seen FROM "
            "previous_secret_sightings "
            "WHERE secret_hash = ?", (digest,)).fetchone()
    return row[0] if row else today


def previous_secret_first_seen(db_path, previous_secret):
    """Stored first-seen date for this previous secret, or
    "" when never sighted. Read-only; recording happens in
    record_previous_secret_sighting."""
    if not previous_secret:
        return ""
    try:
        with _connect(db_path) as conn:
            row = conn.execute(
                "SELECT first_seen FROM "
                "previous_secret_sightings "
                "WHERE secret_hash = ?",
                (_previous_secret_hash(previous_secret),)
            ).fetchone()
    except Exception:
        return ""
    return row[0] if row else ""


def purge_stale_previous_secret_sightings(
        db_path, configured_secrets=(), now=None):
    """Delete first-sighting rows older than the retention
    window whose secret is no longer configured (track
    BR). Configured secrets keep their row however old, so
    the missing-date clock never resets under a live
    previous secret. Old overdue-alert claims go too.
    Returns the number of rows deleted."""
    moment = now or datetime.now(timezone.utc)
    cutoff = (moment.date() - timedelta(
        days=PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS)
    ).isoformat()
    keep = [_previous_secret_hash(secret)
            for secret in configured_secrets if secret]
    deleted = 0
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # Retention runs from last_seen, the latest day
        # the secret was configured, falling back to
        # first_seen for rows from before last_seen
        # existed. A secret configured yesterday keeps
        # its clock however old the first sighting is.
        seen = ("COALESCE(NULLIF(last_seen, ''), "
                "first_seen)")
        if keep:
            marks = ", ".join("?" for _ in keep)
            cursor = conn.execute(
                "DELETE FROM previous_secret_sightings "
                f"WHERE {seen} < ? AND secret_hash "
                f"NOT IN ({marks})", [cutoff] + keep)
        else:
            cursor = conn.execute(
                "DELETE FROM previous_secret_sightings "
                f"WHERE {seen} < ?", (cutoff,))
        deleted += cursor.rowcount
        cursor = conn.execute(
            "DELETE FROM previous_secret_alerts "
            "WHERE alert_date < ?", (cutoff,))
        deleted += cursor.rowcount
    return deleted


def claim_previous_secret_alert(
        db_path, previous_secret, alert_date):
    """True when today's overdue alert still needs sending
    for this previous secret (track BR). The claim row is
    pending until mark_previous_secret_alert_sent, so a
    failed delivery or a crash after claiming retries on
    a later tick instead of silencing the day. Only a
    hash is stored."""
    if not previous_secret:
        return False
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "INSERT OR IGNORE INTO previous_secret_alerts "
            "(secret_hash, alert_date, sent) "
            "VALUES (?, ?, 0)", (digest, alert_date))
        row = conn.execute(
            "SELECT sent FROM previous_secret_alerts "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date)).fetchone()
    return bool(row) and not row[0]


def mark_previous_secret_alert_sent(
        db_path, previous_secret, alert_date):
    """Mark today's overdue alert delivered, so later
    ticks the same day stay quiet."""
    if not previous_secret:
        return
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "UPDATE previous_secret_alerts SET sent = 1 "
            "WHERE secret_hash = ? AND alert_date = ?",
            (_previous_secret_hash(previous_secret),
             alert_date))


PREVIOUS_SECRET_ALERT_SNOOZE_DAYS = (1, 3, 7)


def _ensure_audit_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS audit_log ("
        "id INTEGER PRIMARY KEY, "
        "actor_user_id INTEGER, "
        "workspace_id INTEGER, "
        "dataset_id INTEGER, "
        "event_type TEXT NOT NULL, "
        "summary TEXT NOT NULL, "
        "metadata_json TEXT NOT NULL, "
        "created_at TEXT NOT NULL)")


def snooze_previous_secret_alert(
        db_path, previous_secret, previous_key_id=None,
        days=1, actor_user_id=None, now=None,
        since_text="", override=False, override_until=""):
    """Snooze the daily overdue alert for this previous
    secret (track BT). Returns the last snoozed date
    (YYYY-MM-DD), or "" for an invalid request. The
    fourteen-day cutoff is unaffected: snoozing silences
    the reminder, never the retirement. A snooze may not
    cover the final two days before the cutoff unless
    the override is in effect (track BV): those are the
    last alerts that can still prompt removal in time.
    Audited with the day count only, never the secret
    value."""
    if not previous_secret or days not in \
            PREVIOUS_SECRET_ALERT_SNOOZE_DAYS:
        return ""
    moment = now or datetime.now(timezone.utc)
    until = (moment.date() + timedelta(days=days - 1)
             ).isoformat()
    if not previous_override_effective(
            override, override_until, now=moment):
        corrected = corrected_previous_secret_since(
            db_path, previous_secret)
        basis_text = corrected or (since_text or "").strip()
        first_seen = record_previous_secret_sighting(
            db_path, previous_secret, previous_key_id,
            now=moment)
        candidates = [
            parse_previous_since(text).date()
            for text in (basis_text, first_seen)
            if parse_previous_since(text) is not None]
        if candidates:
            basis = min(candidates)
            final_start = basis + timedelta(
                days=PREVIOUS_SECRET_REFUSE_DAYS - 1)
            final_end = basis + timedelta(
                days=PREVIOUS_SECRET_REFUSE_DAYS)
            if moment.date() <= final_end and \
                    until >= final_start.isoformat():
                return ""
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        _ensure_audit_table(conn)
        columns = [row[1] for row in conn.execute(
            "PRAGMA table_info("
            "previous_secret_alert_snoozes)")]
        if "total_days" not in columns:
            conn.execute(
                "ALTER TABLE "
                "previous_secret_alert_snoozes "
                "ADD COLUMN total_days INTEGER "
                "NOT NULL DEFAULT 0")
        row = conn.execute(
            "SELECT total_days FROM "
            "previous_secret_alert_snoozes "
            "WHERE secret_hash = ?", (digest,)).fetchone()
        total = (row[0] if row else 0) + days
        # Cumulative cap (track BT review): renewable
        # snoozes must not silence the alert for the
        # whole window. Seven days total per secret,
        # then the daily alert resumes for good.
        if total > max(PREVIOUS_SECRET_ALERT_SNOOZE_DAYS):
            return ""
        conn.execute(
            "INSERT INTO previous_secret_alert_snoozes "
            "(secret_hash, key_id, snoozed_until, "
            "created_at, total_days) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "key_id = excluded.key_id, "
            "snoozed_until = excluded.snoozed_until, "
            "created_at = excluded.created_at, "
            "total_days = excluded.total_days",
            (digest, previous_key_id or "", until,
             _utc_now(), total))
        _audit(
            conn, "previous_secret_alert_snoozed",
            "Overdue previous-secret alert snoozed",
            actor_user_id=actor_user_id, days=days,
            total_days=total, snoozed_until=until)
    return until


def void_previous_secret_alert_snooze(db_path, digest):
    """Delete a snooze row by secret hash (track BX
    review): a snooze ignored because the override
    expired must not silently reactivate if the
    override is renewed later."""
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "DELETE FROM previous_secret_alert_snoozes "
            "WHERE secret_hash = ?", (digest,))


def previous_secret_alert_snoozed_until(
        db_path, previous_secret, now=None):
    """Last snoozed date when the overdue alert is
    currently snoozed for this secret, else "". A snooze
    covering today suppresses today's alert; the alert
    resumes the day after snoozed_until."""
    if not previous_secret:
        return ""
    return _snoozed_until_for_hash(
        db_path, _previous_secret_hash(previous_secret),
        now=now)


def _snoozed_until_for_hash(db_path, digest, now=None):
    moment = now or datetime.now(timezone.utc)
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            row = conn.execute(
                "SELECT snoozed_until FROM "
                "previous_secret_alert_snoozes "
                "WHERE secret_hash = ?",
                (digest,)).fetchone()
    except Exception:
        return ""
    if not row:
        return ""
    return row[0] if row[0] >= \
        moment.date().isoformat() else ""


def correct_previous_secret_since(
        db_path, previous_secret, previous_key_id=None,
        corrected_since="", reason="",
        actor_user_id=None, now=None):
    """Record a corrected rotation date (track BT), for
    an erroneously old DATAWATCH_SECRET_PREVIOUS_SINCE.
    Returns (True, "") or (False, plain error). The
    earliest-credible rule still binds: the corrected
    date may not be later than the first sighting, so a
    correction can repair a date recorded too old but
    can never extend the window past fourteen days from
    first sighting. A reason is required and audited;
    the secret value is never stored."""
    if not previous_secret:
        return False, "No previous secret is configured."
    corrected = (corrected_since or "").strip()
    parsed = parse_previous_since(corrected)
    if parsed is None:
        return False, (
            "The corrected date is not a YYYY-MM-DD date.")
    moment = now or datetime.now(timezone.utc)
    if (moment.date() - parsed.date()).days < -1:
        return False, (
            "The corrected date is in the future, so the "
            "previous secret age cannot be judged from it.")
    reason = " ".join((reason or "").split())[:200]
    if not reason:
        return False, (
            "A short reason is required, so the correction "
            "can be audited later.")
    first_seen = record_previous_secret_sighting(
        db_path, previous_secret, previous_key_id, now=now)
    if first_seen and corrected > first_seen:
        return False, (
            "The corrected date is later than the first "
            f"sighting ({first_seen}), the first day this "
            "deployment saw this secret configured. The "
            "earliest "
            "credible date wins, so a correction cannot "
            "extend the window past fourteen days from "
            "first sighting; nothing was saved.")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        _ensure_audit_table(conn)
        conn.execute(
            "INSERT INTO "
            "previous_secret_since_corrections "
            "(secret_hash, key_id, corrected_since, "
            "reason, actor_user_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "key_id = excluded.key_id, "
            "corrected_since = excluded.corrected_since, "
            "reason = excluded.reason, "
            "actor_user_id = excluded.actor_user_id, "
            "created_at = excluded.created_at",
            (_previous_secret_hash(previous_secret),
             previous_key_id or "", corrected, reason,
             actor_user_id, _utc_now()))
        _audit(
            conn, "previous_secret_since_corrected",
            "Previous-secret rotation date corrected",
            actor_user_id=actor_user_id,
            reason_given=True,
            corrected_since=corrected,
            first_seen=first_seen)
    return True, ""


def corrected_previous_secret_since(db_path,
                                    previous_secret):
    """Admin-corrected rotation date for this secret, or
    "". When present it replaces the environment date
    for age, alert, and live-cutoff judging; the first
    sighting still caps the window."""
    if not previous_secret:
        return ""
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            row = conn.execute(
                "SELECT corrected_since FROM "
                "previous_secret_since_corrections "
                "WHERE secret_hash = ?",
                (_previous_secret_hash(previous_secret),)
            ).fetchone()
    except Exception:
        return ""
    return row[0] if row else ""


OPS_REAUTH_LIMIT = 5
OPS_REAUTH_IP_LIMIT = 15
OPS_REAUTH_GLOBAL_LIMIT = 30
OPS_REAUTH_WINDOW_SECONDS = 900
# Track CE: an unheartbeated reservation (hung or
# crashed check) frees its slot after thirty seconds;
# a live check heartbeats well inside that, so the
# shorter lease only bites checks nobody is running.
OPS_REAUTH_RESERVATION_LEASE_SECONDS = 30
# Track CE: in-flight reservations cap separately from
# the failure caps above. Hung reservations can fill
# the in-flight slots and make new checks wait half a
# minute, but they never trigger a fifteen-minute
# failure lockout for anyone: only confirmed failures
# (and converted cycle expiries, admin scope only)
# count toward the failure caps. The in-flight caps
# are the parallel-guess bound while checks run.
OPS_REAUTH_INFLIGHT_ADMIN_LIMIT = 2
OPS_REAUTH_INFLIGHT_IP_LIMIT = 5
OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT = 12
# Track CC: the first few expired reservations inside
# the window are free (a crash mid-check stays cheap);
# each expiry past that counts as a failure toward the
# admin cap, so one session cannot hold step-up checks
# blocked forever by reserving and letting slots expire.
OPS_REAUTH_CYCLE_FREE_LIMIT = 3
# A heartbeat may extend a reservation lease while
# verification is still running, but never past this
# total from the original reservation. The bound stays
# well under a third of the window (track CC review):
# even at maximum lease length, repeated expiries
# convert fast enough to reach the admin cap inside
# one window instead of cycling forever below it.
OPS_REAUTH_RESERVATION_MAX_SECONDS = 150


def _purge_ops_reauth_rows(conn, stamp):
    """Drop rows past the fifteen-minute window and
    settle reserved rows past their lease (tracks CA,
    CC): a crash between reserving an attempt slot and
    verifying the password must not count for the whole
    window, but repeated expired reservations past the
    free threshold convert into failures counted toward
    the admin cap only, stamped at lease expiry so a
    late purge cannot stretch the penalty. Free expiries
    stay as cycle history until they leave the window.
    Returns rows deleted plus expiries settled."""
    expired = conn.execute(
        "SELECT rowid, user_id, failed_at, pool "
        "FROM ops_reauth_failures "
        "WHERE reserved = 1 AND failed_at <= ? "
        "AND failed_at > ? "
        "ORDER BY failed_at, rowid",
        (stamp - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
         stamp - OPS_REAUTH_WINDOW_SECONDS
         - OPS_REAUTH_RESERVATION_LEASE_SECONDS)).fetchall()
    for row in expired:
        prior = conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND cycle = 1 AND failed_at > ?",
            (row[1], row[3],
             stamp - OPS_REAUTH_WINDOW_SECONDS)
        ).fetchone()[0]
        expiry = row[2] + OPS_REAUTH_RESERVATION_LEASE_SECONDS
        if prior >= OPS_REAUTH_CYCLE_FREE_LIMIT:
            conn.execute(
                "UPDATE ops_reauth_failures "
                "SET reserved = 0, cycle = 1, "
                "admin_only = 1, failed_at = ? "
                "WHERE rowid = ? AND reserved = 1",
                (expiry, row[0]))
        else:
            conn.execute(
                "UPDATE ops_reauth_failures "
                "SET reserved = 2, cycle = 1, "
                "admin_only = 1, failed_at = ? "
                "WHERE rowid = ? AND reserved = 1",
                (expiry, row[0]))
    cursor = conn.execute(
        "DELETE FROM ops_reauth_failures "
        "WHERE failed_at <= ?",
        (stamp - OPS_REAUTH_WINDOW_SECONDS,))
    return cursor.rowcount + len(expired)


def _ops_reauth_moment(now):
    moment = now or datetime.now(timezone.utc)
    return moment.timestamp()


def ops_reauth_locked(db_path, user_id, now=None,
                      pool="ops"):
    """True when this admin has five failed step-up
    checks inside fifteen minutes (track BX). Stored
    in the database, so the limit survives a restart;
    rows past the window are purged on every check."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        row = conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND admin_cleared = 0 AND reserved = 0",
            (user_id, pool)).fetchone()
    return bool(row and row[0] >= OPS_REAUTH_LIMIT)


def ops_reauth_failures_in_window(db_path, user_id,
                                   now=None, pool="ops"):
    """Failed step-up checks inside the window, and
    when the oldest leaves it (track BX review: the
    operator sees attempts left and the unlock time
    instead of a surprise lockout)."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND admin_cleared = 0 AND reserved = 0 "
            "ORDER BY failed_at",
            (user_id, pool)).fetchall()
    unlock = ""
    if rows:
        unlock = datetime.fromtimestamp(
            rows[0][0] + OPS_REAUTH_WINDOW_SECONDS,
            timezone.utc).strftime("%H:%M UTC")
    return len(rows), unlock


def ops_reauth_spray_locked(db_path, ip_key, now=None,
                            pool="ops",
                            global_cap=True):
    """Spray caps across admins (track BY): one client
    address failing against many admins, or failures
    from everywhere at once, lock step-up checks even
    when no single admin reached the per-admin limit.
    Returns (scope, unlock) with scope "ip", "global",
    or "" when neither cap is hit. Signing in is never
    affected; this only gates the ops password check."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        ip_rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE ip_key = ? AND pool = ? "
            "AND admin_only = 0 AND reserved = 0 "
            "ORDER BY failed_at",
            (ip_key or "", pool)).fetchall() if ip_key else []
        all_rows = conn.execute(
            "SELECT failed_at FROM ops_reauth_failures "
            "WHERE pool = ? AND admin_only = 0 "
            "AND reserved = 0 "
            "ORDER BY failed_at", (pool,)).fetchall()
    caps = [("ip", ip_rows, OPS_REAUTH_IP_LIMIT)]
    if global_cap:
        caps.append(("global", all_rows,
                     OPS_REAUTH_GLOBAL_LIMIT))
    for scope, rows, limit in caps:
        if len(rows) >= limit:
            unlock = datetime.fromtimestamp(
                rows[0][0] + OPS_REAUTH_WINDOW_SECONDS,
                timezone.utc).strftime("%H:%M UTC")
            return scope, unlock
    return "", ""


def record_ops_reauth_failure(db_path, user_id,
                              now=None, ip_key="",
                              reserve=False, pool="ops",
                              global_cap=True):
    """Record one failed step-up check (track BX), or
    reserve an attempt slot before verification when
    reserve is set (tracks BY, CA). Reservations count
    toward the separate in-flight caps (track CE) for
    a thirty-second lease, extended by heartbeat while
    verification runs, then expire unless confirmed as
    a failure; they never count toward the failure
    caps, so hung checks cannot lock anyone out.
    Failures past any failure limit are not recorded,
    so retrying while locked never extends the wait."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # Atomic purge, count, and insert (track BX
        # review): parallel requests must not all read
        # a count below the limit in one burst.
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        counts = conn.execute(
            "SELECT "
            "SUM(user_id = ? AND admin_cleared = 0 "
            "AND reserved = 0), "
            "SUM(ip_key = ? AND admin_only = 0 "
            "AND reserved = 0), "
            "SUM(admin_only = 0 AND reserved = 0), "
            "SUM(user_id = ? AND reserved = 1), "
            "SUM(ip_key = ? AND reserved = 1), "
            "SUM(reserved = 1) "
            "FROM ops_reauth_failures WHERE pool = ?",
            (user_id, ip_key or "",
             user_id, ip_key or "", pool)).fetchone()
        (user_count, ip_count, total, user_inflight,
         ip_inflight, total_inflight) = (
            counts[0] or 0, counts[1] or 0,
            counts[2] or 0, counts[3] or 0,
            counts[4] or 0, counts[5] or 0)
        failures_ok = (
            user_count < OPS_REAUTH_LIMIT
            and (not ip_key
                 or ip_count < OPS_REAUTH_IP_LIMIT)
            and (not global_cap
                 or total < OPS_REAUTH_GLOBAL_LIMIT))
        inflight_ok = (
            user_inflight
            < OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
            and (not ip_key
                 or ip_inflight
                 < OPS_REAUTH_INFLIGHT_IP_LIMIT)
            and total_inflight
            < OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT)
        if failures_ok and (inflight_ok
                            or not reserve):
            cursor = conn.execute(
                "INSERT INTO ops_reauth_failures "
                "(user_id, failed_at, ip_key, reserved, "
                "reserved_since, pool) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, stamp, ip_key or "",
                 1 if reserve else 0,
                 stamp if reserve else 0, pool))
            return cursor.lastrowid
    return None


def heartbeat_ops_reauth_reservation(db_path, row_id,
                                     now=None):
    """Extend a live reservation lease while password
    verification is still running (track CC), so a slow
    check under load does not lose its slot and admit an
    extra guessing wave. Bounded: the lease never
    extends past the maximum total from the original
    reservation, and an already-expired reservation is
    never resurrected. Returns True when extended."""
    if not row_id:
        return False
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET failed_at = MIN(?, reserved_since + ?) "
            "WHERE rowid = ? AND reserved = 1 "
            "AND failed_at > ? "
            "AND reserved_since > 0 "
            "AND reserved_since > ?",
            (stamp,
             OPS_REAUTH_RESERVATION_MAX_SECONDS
             - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             row_id,
             stamp - OPS_REAUTH_RESERVATION_LEASE_SECONDS,
             stamp - OPS_REAUTH_RESERVATION_MAX_SECONDS))
        return cursor.rowcount > 0


def release_ops_reauth_attempt(db_path, row_id):
    """Drop a reserved attempt row after a successful
    check (track BY review): the reservation holds an
    in-flight slot while verification runs (track CE),
    so a parallel burst cannot guess past the
    in-flight caps."""
    if not row_id:
        return
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "DELETE FROM ops_reauth_failures "
            "WHERE rowid = ? AND reserved = 1",
            (row_id,))


def confirm_ops_reauth_failure(db_path, row_id,
                               user_id=None, ip_key="",
                               now=None, pool="ops"):
    """Convert a reserved attempt slot into a recorded
    failure after the password check fails (track CA):
    the row then counts for the full window instead of
    expiring with the reservation lease. Confirmation
    is stamped at confirmation time and re-inserts the
    failure if a slow verification outlived the lease
    and the row was already purged, so slowing the
    check down cannot make a failure vanish."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET reserved = 0, cycle = 0, "
            "admin_only = 0, reserved_since = 0, "
            "failed_at = ? "
            "WHERE rowid = ?",
            (stamp, row_id)) if row_id else None
        if (cursor is None or cursor.rowcount == 0) \
                and user_id is not None:
            conn.execute(
                "INSERT INTO ops_reauth_failures "
                "(user_id, failed_at, ip_key, reserved, "
                "pool) VALUES (?, ?, ?, 0, ?)",
                (user_id, stamp, ip_key or "", pool))


def purge_ops_reauth_failures(db_path, now=None):
    """Delete expired limiter rows (tracks CA, CC):
    failures past the window, with reservations past
    their lease settled as cycle history or admin-cap
    failures. The scheduler runs this hourly so rows do
    not linger until the next password check. Returns
    the count deleted plus expiries settled."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        return _purge_ops_reauth_rows(conn, stamp)


def settle_interrupted_reservations(db_path, now=None,
                                    started_before=None):
    """Settle reservations left by a previous process
    (track CE): a deploy or restart mid-check is not
    the admin cycling slots, so reservations that
    predate this process settle free once, consuming
    none of the cycle allowance and converting to no
    failure. The app runs this on its first request,
    scoped to reservations created before it started
    (track CE review), so a rolling deploy cannot
    settle checks the old instance started after the
    new one; settled rows are marked so a later
    restart does not settle them again. A check that
    somehow still confirms afterwards records its
    failure as usual. Returns how many settled."""
    stamp = _ops_reauth_moment(now)
    scope = ""
    params = [OPS_REAUTH_RESERVATION_LEASE_SECONDS, stamp]
    if started_before is not None:
        scope = (" AND (reserved_since = 0 "
                 "OR reserved_since < ?)")
        params.append(started_before)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE ops_reauth_failures "
            "SET reserved = 2, cycle = 0, "
            "admin_only = 1, "
            "failed_at = CASE WHEN reserved_since > 0 "
            "THEN reserved_since + ? ELSE ? END "
            "WHERE reserved = 1" + scope,
            params)
        return cursor.rowcount


def ops_reauth_inflight(db_path, now=None, pool="ops"):
    """Live in-flight password checks and the oldest
    one's age in seconds (track CE), for the ops
    page. Count and age only, never whose checks they
    are. Expired reservations settle first, so a hung
    check stops showing once its lease runs out."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        row = conn.execute(
            "SELECT COUNT(*), "
            "MIN(CASE WHEN reserved_since > 0 "
            "THEN reserved_since ELSE failed_at END) "
            "FROM ops_reauth_failures "
            "WHERE reserved = 1 AND pool = ?",
            (pool,)).fetchone()
    count = row[0] or 0
    if not count or row[1] is None:
        return 0, None
    return count, max(0, int(stamp - row[1]))


def ops_reauth_inflight_scope(db_path, user_id,
                              ip_key="", now=None,
                              pool="ops"):
    """Which in-flight cap is full (track CE review):
    "admin", "ip", "global", or "" when none is, so
    the busy refusal can name the scope instead of
    leaving the operator to guess."""
    stamp = _ops_reauth_moment(now)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        _purge_ops_reauth_rows(conn, stamp)
        counts = conn.execute(
            "SELECT "
            "SUM(user_id = ? AND reserved = 1), "
            "SUM(ip_key = ? AND reserved = 1), "
            "SUM(reserved = 1) "
            "FROM ops_reauth_failures WHERE pool = ?",
            (user_id, ip_key or "", pool)).fetchone()
    if (counts[0] or 0) >= OPS_REAUTH_INFLIGHT_ADMIN_LIMIT:
        return "admin"
    if ip_key and (counts[1] or 0) >= \
            OPS_REAUTH_INFLIGHT_IP_LIMIT:
        return "ip"
    if (counts[2] or 0) >= \
            OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT:
        return "global"
    return ""


def reset_ops_reauth_failures(db_path, user_id,
                              before_row_id=None,
                              pool="ops"):
    """Clear this admin's step-up failures after a
    successful check (tracks BX, CA). Only the admin
    scope clears: the rows stay counted toward the
    address and global spray caps until they leave
    the window, so one success cannot wash out a
    spray history. Failures confirmed while this
    check was verifying (row ids after the successful
    attempt's reservation) still count: a slow success
    must not launder guesses made alongside it. Cycle
    history from expired reservations (track CC) clears
    with the same bound, so a proven admin regains the
    free expiry threshold."""
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # The bound includes the successful attempt's
        # own row: if its reservation expired and
        # settled as a converted cycle failure while
        # verification ran, the proven success clears
        # it. Guesses confirmed alongside carry later
        # row ids and still count.
        bound = " AND rowid <= ?" if before_row_id else ""
        params = ((user_id, pool, before_row_id)
                  if before_row_id else (user_id, pool))
        conn.execute(
            "UPDATE ops_reauth_failures "
            "SET admin_cleared = 1, cycle = 0 "
            "WHERE user_id = ? AND pool = ? "
            "AND reserved = 0" + bound,
            params)
        conn.execute(
            "DELETE FROM ops_reauth_failures "
            "WHERE user_id = ? AND pool = ? "
            "AND reserved = 2" + bound,
            params)


def audit_ops_reauth_failure(db_path, actor_user_id,
                             action, pool="ops",
                             dataset_id=None):
    """Audit a failed step-up password check (track
    BV; signing pool track DC). Action name only,
    never the password or any secret value."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        if pool == "ops":
            _audit(
                conn,
                "previous_secret_ops_reauth_failed",
                "Admin ops step-up password check failed",
                actor_user_id=actor_user_id, action=action)
        else:
            _audit(
                conn, "webhook_signing_step_up_failed",
                "Webhook signing step-up password "
                "check failed",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id, action=action)


def audit_ops_reauth_spray_lock(db_path, actor_user_id,
                                action, scope,
                                pool="ops",
                                dataset_id=None):
    """Audit a spray-cap refusal (track BY). Scope and
    action names only, never the address or password."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        # One audit per scope per window (track BY
        # review): locked refusals are cheap to trigger
        # and must not flood the audit log.
        event = (
            "previous_secret_ops_reauth_spray_locked"
            if pool == "ops" else
            "webhook_signing_step_up_spray_locked")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND metadata_json LIKE ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,
             '%"scope": "' + scope + '"%')).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up locked by spray limit"
            if pool == "ops" else
            "Webhook signing step-up locked by "
            "spray limit",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id, scope=scope)


def audit_ops_reauth_inflight_refusal(db_path,
                                      actor_user_id,
                                      action, pool="ops",
                                      dataset_id=None):
    """Audit an in-flight saturation refusal (track
    CE). Action name only, never the address or
    password; one audit per window so cheap refusals
    cannot flood the log."""
    with _connect(db_path) as conn:
        _ensure_audit_table(conn)
        event = (
            "previous_secret_ops_reauth_inflight_refused"
            if pool == "ops" else
            "webhook_signing_step_up_inflight_refused")
        recent = conn.execute(
            "SELECT 1 FROM audit_log WHERE event_type = ? "
            "AND created_at >= datetime('now', "
            "'-15 minutes') LIMIT 1",
            (event,)).fetchone()
        if recent:
            return
        _audit(
            conn, event,
            "Admin ops step-up refused, checks in flight"
            if pool == "ops" else
            "Webhook signing step-up refused, "
            "checks in flight",
            actor_user_id=actor_user_id, action=action,
            dataset_id=dataset_id)


def recent_overdue_previous_secrets(db_path, now=None,
                                    within_days=3):
    """Sighted previous secrets configured recently and
    past the seven-day window (track BT combined alert):
    alternating previous secrets each used to alert on
    their own day. Returns dicts with hash, key id,
    first_seen, and age from first sighting. Hashes and
    labels only, never values."""
    moment = now or datetime.now(timezone.utc)
    recent = (moment.date() - timedelta(
        days=within_days)).isoformat()
    out = []
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            rows = conn.execute(
                "SELECT secret_hash, key_id, first_seen, "
                "last_seen FROM "
                "previous_secret_sightings "
                "WHERE COALESCE(NULLIF(last_seen, ''), "
                "first_seen) >= ?", (recent,)).fetchall()
    except Exception:
        return out
    for digest, key_id, first_seen, last_seen in rows:
        age = previous_secret_age_days(
            first_seen, now=moment)
        if age is not None and \
                age > PREVIOUS_SECRET_WARN_DAYS:
            out.append({
                "secret_hash": digest,
                "key_id": key_id or "",
                "first_seen": first_seen,
                "age_days": age,
            })
    return out


def claim_combined_previous_secret_alert(db_path,
                                         alert_date):
    """True when today's combined overdue alert still
    needs sending (track BT): one claim per day across
    all previous secrets, pending until marked sent, so
    alternating secrets share one daily alert."""
    digest = _previous_secret_hash(
        "combined-previous-secret-alert")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "INSERT OR IGNORE INTO previous_secret_alerts "
            "(secret_hash, alert_date, sent) "
            "VALUES (?, ?, 0)", (digest, alert_date))
        row = conn.execute(
            "SELECT sent FROM previous_secret_alerts "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date)).fetchone()
    return bool(row) and not row[0]


def mark_combined_previous_secret_alert_sent(
        db_path, alert_date):
    digest = _previous_secret_hash(
        "combined-previous-secret-alert")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "UPDATE previous_secret_alerts SET sent = 1 "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date))


# One plain log line per day when the live cutoff stops the
# previous secret verifying, keyed by database and secret
# hash so repeated form posts do not flood the log.
_previous_cutoff_logged = {}


def previous_secret_for_verification(
        db_path, previous_secret, since_text="",
        override=False, override_until="",
        previous_key_id=None, now=None):
    """The previous secret when it may still verify right
    now, else "" (track BP). Records the first sighting
    when no rotation date is configured, so the grace and
    cutoff clocks start even when the date was omitted.
    Callers pass the result as previous_secret, so past
    fourteen days old-key tokens and fingerprints stop
    verifying in a running process, override permitting,
    while current-key verification is untouched."""
    if not previous_secret:
        return ""
    corrected = corrected_previous_secret_since(
        db_path, previous_secret)
    if corrected:
        since_text = corrected
    first_seen = ""
    try:
        # Always consult the sighting, even with a recorded
        # date, so a late-recorded date cannot extend the
        # window past fourteen days from first sighting.
        first_seen = record_previous_secret_sighting(
            db_path, previous_secret, previous_key_id,
            now=now)
    except Exception:
        if parse_previous_since(since_text) is None:
            # No date and no sighting record: fail closed
            # for the previous secret only, so a database
            # fault cannot keep it verifying forever. The
            # current secret is unaffected.
            log.warning(
                "previous secret sighting could not be "
                "recorded and no rotation date is set; "
                "previous secret does not verify")
            return ""
        first_seen = ""
    if previous_secret_verification_allowed(
            previous_secret, since_text, override,
            override_until, first_seen, now=now):
        return previous_secret
    moment = now or datetime.now(timezone.utc)
    key = (str(db_path),
           _previous_secret_hash(previous_secret))
    if _previous_cutoff_logged.get(key) != \
            moment.date().isoformat():
        _previous_cutoff_logged[key] = \
            moment.date().isoformat()
        log.warning(
            "previous secret past the %s-day limit no "
            "longer verifies form tokens or fingerprints; "
            "remove DATAWATCH_SECRET_PREVIOUS, its key "
            "id, its date, and any override, then restart",
            PREVIOUS_SECRET_REFUSE_DAYS)
    return ""


def previous_secret_guard(previous_secret, since_text="",
                          override=False, now=None,
                          override_until="",
                          corrected_since=""):
    """(error, warning) for the previous-secret retirement
    guard (track BO). The rotation window is seven days,
    the longest token or claim life; a previous secret left
    configured past that only widens who can sign tokens.
    With a recorded start date, startup warns loudly after
    seven days and refuses after fourteen unless the
    operator sets the explicit override. An unparseable or
    future date refuses: the guard cannot judge age from
    it, and silently ignoring it would defeat the guard.
    Without a recorded date the age is unknown, so startup
    warns and asks for the date to be recorded. The
    override may carry an expiry date (track BP): an
    unparseable expiry refuses, and past the expiry the
    override no longer holds the window open. A recorded
    correction newer than the environment date is judged
    instead (track BV), so a restart does not refuse on
    a date the operator already corrected; the mismatch
    warning remains until the environment matches."""
    if not previous_secret:
        return "", ""
    until_text = (override_until or "").strip()
    if until_text and parse_previous_since(until_text) \
            is None:
        return (
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL is "
            "not a YYYY-MM-DD date, so the override expiry "
            "cannot be judged. Set it to the last day the "
            "override may hold the rotation window open, "
            "or remove it and the override together."), ""
    override_on = previous_override_effective(
        override, until_text, now=now)
    text = (since_text or "").strip()
    corrected = (corrected_since or "").strip()
    mismatch = ""
    if parse_previous_since(corrected) is not None and (
            parse_previous_since(text) is None
            or corrected > text):
        mismatch = (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is "
            + (text or "not set")
            + " but a corrected rotation date of "
            + corrected
            + " is recorded, so startup judged the "
            "corrected date. Fix "
            "DATAWATCH_SECRET_PREVIOUS_SINCE to match "
            "the correction.")
        text = corrected
    if not text:
        return "", (
            "DATAWATCH_SECRET_PREVIOUS is configured but "
            "DATAWATCH_SECRET_PREVIOUS_SINCE is not set, so "
            "its age is unknown. Record the rotation date "
            "(YYYY-MM-DD) and remove the previous pair "
            "seven days after rotating.")
    if parse_previous_since(text) is None:
        return (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is not a "
            "YYYY-MM-DD date, so the previous secret age "
            "cannot be judged. Set it to the rotation "
            "date, or remove DATAWATCH_SECRET_PREVIOUS to "
            "end the rotation window."), ""
    age = previous_secret_age_days(text, now=now)
    if age < -1:
        today = (now or datetime.now(timezone.utc)).date()
        return (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is "
            f"{text}, in the future (server date "
            f"{today.isoformat()} UTC), so the previous "
            "secret age cannot be judged. Set it to the "
            "rotation date, the date the old secret "
            "became the previous secret, in UTC, or "
            "remove DATAWATCH_SECRET_PREVIOUS, "
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID, and "
            "DATAWATCH_SECRET_PREVIOUS_SINCE to end the "
            "rotation window."), ""
    if age > PREVIOUS_SECRET_REFUSE_DAYS \
            and not override_on:
        expired = (
            " The override expired on "
            f"{until_text}, so it no longer applies."
            if override and until_text else "")
        return (
            "DATAWATCH_SECRET_PREVIOUS has been configured "
            f"for {age} days, past the "
            f"{PREVIOUS_SECRET_REFUSE_DAYS}-day limit."
            + expired + " "
            "Tokens and claims live at most seven days, "
            "so remove DATAWATCH_SECRET_PREVIOUS, "
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID, and "
            "DATAWATCH_SECRET_PREVIOUS_SINCE now and "
            "restart; keep DATAWATCH_SECRET as it is. "
            "Only if a longer window is truly needed, "
            "set DATAWATCH_SECRET_PREVIOUS_OVERRIDE=1 "
            "(exactly 1) and restart, then remove all "
            "four variables together."), ""
    if age > PREVIOUS_SECRET_WARN_DAYS:
        return "", (
            "DATAWATCH_SECRET_PREVIOUS has been configured "
            f"for {age} days, past the seven-day rotation "
            "window. Remove the previous pair; startup "
            f"refuses after {PREVIOUS_SECRET_REFUSE_DAYS} "
            "days unless "
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE=1 is set."
            + (" " + mismatch if mismatch else ""))
    return "", mismatch


def key_config_error(key_id, previous_secret="",
                     previous_key_id=None,
                     current_secret=""):
    """Plain operator message when the configured key ids
    cannot work, else "". Startup refuses on any message
    (track BN, fail closed): an invalid current id would
    label new tokens with a fallback that matches nothing
    the operator configured, an invalid previous id would
    silently break rotation verification, and duplicate
    ids make the two secret generations indistinguishable.
    The previous id is only judged when a previous secret
    is configured; without one it labels nothing."""
    if not valid_key_id_format(key_id):
        return (
            "DATAWATCH_SECRET_KEY_ID is not a valid key id. "
            "Use 1 to 32 letters, digits, dashes, or "
            "underscores, for example k2027, or unset it to "
            "use the default label current.")
    if previous_secret:
        if current_secret and hmac.compare_digest(
                str(current_secret).strip().encode(
                    "utf-8", "surrogatepass"),
                str(previous_secret).strip().encode(
                    "utf-8", "surrogatepass")):
            return (
                "DATAWATCH_SECRET_PREVIOUS matches "
                "DATAWATCH_SECRET, so the rotation changed "
                "nothing and the old secret still signs new "
                "tokens. Set DATAWATCH_SECRET to a fresh "
                "value with a fresh "
                "DATAWATCH_SECRET_KEY_ID, or remove "
                "DATAWATCH_SECRET_PREVIOUS if no rotation "
                "is in progress.")
        if not valid_key_id_format(previous_key_id):
            return (
                "DATAWATCH_SECRET_PREVIOUS_KEY_ID is not a "
                "valid key id. Set it to the exact label "
                "the previous secret issued tokens under "
                "(1 to 32 letters, digits, dashes, or "
                "underscores), or remove "
                "DATAWATCH_SECRET_PREVIOUS to end the "
                "rotation window.")
        if key_id == previous_key_id:
            return (
                "DATAWATCH_SECRET_KEY_ID matches "
                "DATAWATCH_SECRET_PREVIOUS_KEY_ID, so the "
                "current and previous secret generations "
                "cannot be told apart. Set a fresh label "
                "for the current secret, for example "
                "k2027, and restart.")
    return ""


def _valid_key_id(key_id, fallback):
    if valid_key_id_format(key_id):
        return key_id
    return fallback


def _secret_ring(secret, previous_secret="", key_id=None,
                 previous_key_id=None):
    """[(key_id, secret)] current first, previous second when
    configured. An empty current secret yields an empty ring
    (direct store callers without a secret keep legacy
    behavior)."""
    ring = []
    if secret:
        ring.append((
            _valid_key_id(key_id, DEFAULT_KEY_ID), secret))
    if previous_secret:
        ring.append((
            _valid_key_id(
                previous_key_id, DEFAULT_PREVIOUS_KEY_ID),
            previous_secret))
    return ring


def legacy_token_accepted(now=None):
    """True while pre-key-id three-part create tokens still
    verify; False from LEGACY_TOKEN_SUNSET on."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < LEGACY_TOKEN_SUNSET


def legacy_fingerprint_accepted(now=None):
    """True while legacy unkeyed claim fingerprints still
    replay; False from LEGACY_FINGERPRINT_SUNSET on."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < LEGACY_FINGERPRINT_SUNSET


def _create_token_sig(secret, user_id, epoch, issued, raw,
                      key_id=None):
    # Epoch-bound tokens (track BI) use a v2 domain so a token
    # issued before a password change, which bumps the account
    # session version folded into the epoch, no longer
    # validates as an unclaimed create capability. Tokens
    # issued without an epoch keep the original signature so
    # direct store callers and tests are unchanged. Key-id
    # tokens (track BJ) use a v3 domain carrying the key id,
    # so the id in the token cannot be swapped to point
    # verification at a different configured secret.
    if key_id:
        message = (
            f"v3:{key_id}:{user_id}:{epoch}:{issued}:{raw}")
    elif epoch:
        message = f"v2:{user_id}:{epoch}:{issued}:{raw}"
    else:
        message = f"{user_id}:{issued}:{raw}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256,
    ).hexdigest()[:32]


def issue_create_token(secret, user_id, epoch="", key_id=None):
    """Server-issued one-time create token, signed for this
    user, so a token planted in a draft or form by someone
    else can never bind a later submission (token fixation).
    192 bits of randomness; separate from the CSRF token.
    Shared by the builder, contract import, and clone forms.
    The signed issuance time bounds an unclaimed token to
    seven days, so a stale cached form is not a live create
    capability forever. The trailing key id names the secret
    generation that signed it, so verification after a
    rotation knows which configured secret to check.
    """
    issued = int(time.time())
    raw = secrets.token_urlsafe(24)
    kid = _valid_key_id(key_id, DEFAULT_KEY_ID)
    sig = _create_token_sig(
        secret, user_id, epoch, issued, raw, key_id=kid)
    return f"{issued}.{raw}.{sig}.{kid}"


def valid_create_token(secret, user_id, token, epoch="",
                       previous_secret="", key_id=None,
                       previous_key_id=None, now=None):
    """The token itself when its signature checks out for this
    user and it was issued within seven days, else ""
    (treated as no token: creates normally with no duplicate
    protection, never binds). A key-id token verifies only
    against the configured secret carrying that id (current
    or previous during a rotation window); a pre-key-id
    three-part token verifies against either configured
    secret with its original signature, until the legacy
    token sunset (track BN), after which it never verifies."""
    parts = (token or "").split(".")
    if len(parts) not in (3, 4):
        return ""
    issued, raw, sig = parts[:3]
    if not raw or not sig or not issued.isdigit():
        return ""
    if not 0 <= int(time.time()) - int(issued) \
            <= CREATE_TOKEN_MAX_AGE:
        return ""
    ring = _secret_ring(
        secret, previous_secret, key_id, previous_key_id)
    if len(parts) == 4:
        token_kid = parts[3]
        candidates = [
            (kid, value) for kid, value in ring
            if kid == token_kid]
        for kid, value in candidates:
            want = _create_token_sig(
                value, user_id, epoch, issued, raw,
                key_id=kid)
            if hmac.compare_digest(sig, want):
                return token
        return ""
    if not legacy_token_accepted(now):
        return ""
    for _kid, value in ring:
        want = _create_token_sig(
            value, user_id, epoch, issued, raw)
        if hmac.compare_digest(sig, want):
            return token
    return ""


def create_token_claimed(db_path, user_id, token):
    """True when this token already created a dataset for the
    user. Possession of the 192-bit raw token is the proof, so
    a claimed token still replays after a password change
    invalidates its epoch-bound signature; only unclaimed
    tokens die with the epoch."""
    if not token or len(token) > 200:
        return False
    with _connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS builder_create_tokens ("
            "user_id INTEGER NOT NULL, token_hash TEXT NOT NULL, "
            "dataset_id INTEGER NOT NULL, created_at TEXT NOT NULL, "
            "fingerprint TEXT, "
            "PRIMARY KEY (user_id, token_hash))"
        )
        row = conn.execute(
            "SELECT 1 FROM builder_create_tokens "
            "WHERE user_id = ? AND token_hash = ?",
            (user_id, hashlib.sha256(token.encode()).hexdigest()),
        ).fetchone()
    return row is not None


def record_invalid_create_token(db_path, user_id):
    """Record one invalid or unsigned create-token attempt and
    return the count inside the window. Only the account and
    time are stored, never the token value. Callers refuse
    plainly once the count passes the limit."""
    now = time.time()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS "
            "create_token_invalid_attempts ("
            "user_id INTEGER NOT NULL, attempted_at REAL NOT NULL)"
        )
        conn.execute(
            "DELETE FROM create_token_invalid_attempts "
            "WHERE user_id = ? AND attempted_at <= ?",
            (user_id, now - INVALID_CREATE_TOKEN_WINDOW),
        )
        count = conn.execute(
            "SELECT COUNT(*) FROM create_token_invalid_attempts "
            "WHERE user_id = ?",
            (user_id,),
        ).fetchone()[0]
        # Attempts past the limit are not recorded, so retrying
        # during a refusal never extends the wait.
        if count <= INVALID_CREATE_TOKEN_LIMIT:
            conn.execute(
                "INSERT INTO create_token_invalid_attempts "
                "(user_id, attempted_at) VALUES (?, ?)",
                (user_id, now),
            )
            count += 1
        return count


def _canonical_payload(payload):
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
    )


def _create_fingerprint(payload):
    """Legacy unkeyed fingerprint. Kept only so claims recorded
    before track BI still replay until
    LEGACY_FINGERPRINT_SUNSET; new claims store the keyed
    form and the legacy values age out with their claims."""
    return hashlib.sha256(
        _canonical_payload(payload).encode()).hexdigest()


def _keyed_create_fingerprint(secret, kind, user_id, payload,
                              key_id=None):
    """HMAC fingerprint, domain-separated per form kind and
    bound to the account, so a leaked database does not let
    anyone test guessed contract contents against stored
    fingerprints offline or correlate identical payloads
    across accounts. With a key id the stored form is
    v2:<key id>:<hmac> and the id is inside the signed
    message; without one it is the track-BI v1 form, kept
    as a verification candidate for claims recorded before
    key ids existed."""
    if key_id:
        return f"v2:{key_id}:" + hmac.new(
            secret.encode(),
            f"datawatch-create-fingerprint:v2:{key_id}:"
            f"{kind}:{user_id}:"
            f"{_canonical_payload(payload)}".encode(),
            hashlib.sha256,
        ).hexdigest()
    return "v1:" + hmac.new(
        secret.encode(),
        f"datawatch-create-fingerprint:v1:{kind}:{user_id}:"
        f"{_canonical_payload(payload)}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _create_fingerprint_candidates(
        secret, previous_secret, kind, user_id, payload,
        key_id=None, previous_key_id=None, now=None):
    """(primary, candidates) for one payload. The primary is
    what a new claim stores: always the current key. The
    candidate list is every stored form an identical retry
    may legitimately carry: the current key, the previous
    key during a rotation window, the track-BI v1 form under
    either configured secret, and the legacy unkeyed form
    until its sunset. Without a secret the legacy form is
    both, preserving direct-caller behavior."""
    legacy = _create_fingerprint(payload)
    ring = _secret_ring(
        secret, previous_secret, key_id, previous_key_id)
    if not ring:
        return legacy, [legacy]
    primary = _keyed_create_fingerprint(
        ring[0][1], kind, user_id, payload, key_id=ring[0][0])
    candidates = [primary]
    for kid, value in ring:
        candidates.append(_keyed_create_fingerprint(
            value, kind, user_id, payload, key_id=kid))
        candidates.append(_keyed_create_fingerprint(
            value, kind, user_id, payload))
    if legacy_fingerprint_accepted(now):
        candidates.append(legacy)
    return primary, list(dict.fromkeys(candidates))


def _claim_create_token(conn, user_id, token, fingerprint,
                        kind="builder", source_id=None,
                        result_name=None, legacy_fingerprint=None):
    """Look up a claimed create token inside the caller's
    immediate transaction. Returns (dataset_id, state) with
    state replay, mismatch, gone, or expired when the token
    already created a dataset, else None. The seven-day
    window starts at first successful creation and never
    slides; an expired claim is a 409 state, never a silent
    second create or resurrection. Only the token hash, a
    payload fingerprint, and (for clones) the source id and
    resulting name are stored, so a retry after the source
    was deleted can still be checked for a changed source
    or name even though the source contract is unknowable.
    """
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=7)).isoformat()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS builder_create_tokens ("
        "user_id INTEGER NOT NULL, token_hash TEXT NOT NULL, "
        "dataset_id INTEGER NOT NULL, created_at TEXT NOT NULL, "
        "fingerprint TEXT, "
        "PRIMARY KEY (user_id, token_hash))"
    )
    for column, decl in (
            ("fingerprint", "TEXT"), ("kind", "TEXT"),
            ("source_id", "INTEGER"), ("result_name", "TEXT")):
        _add_column_if_missing(
            conn, "builder_create_tokens", column, decl)
    row = conn.execute(
        "SELECT dataset_id, fingerprint, kind, created_at, "
        "source_id, result_name FROM builder_create_tokens "
        "WHERE user_id = ? AND token_hash = ?",
        (user_id, hashlib.sha256(token.encode()).hexdigest()),
    ).fetchone()
    if row is None:
        return None
    if row[3] <= cutoff:
        return row[0], "expired"
    alive = conn.execute(
        "SELECT 1 FROM datasets WHERE id = ? AND user_id = ?",
        (row[0], user_id),
    ).fetchone()
    if alive is None:
        return row[0], "gone"
    # Rows predating the kind column are builder claims.
    if (row[2] or "builder") != kind:
        return row[0], "mismatch"
    if source_id is not None and row[4] is not None \
            and row[4] != source_id:
        return row[0], "mismatch"
    if result_name and row[5] is not None \
            and row[5] != result_name:
        return row[0], "mismatch"
    if fingerprint is not None and row[1] is not None:
        # fingerprint is one stored form or the candidate
        # list for an identical retry across secret
        # generations; legacy_fingerprint is an extra
        # candidate kept for older callers.
        candidates = (
            list(fingerprint)
            if isinstance(fingerprint, (list, tuple))
            else [fingerprint])
        if legacy_fingerprint is not None:
            candidates.append(legacy_fingerprint)
        # Compare every candidate without short-circuiting,
        # so timing does not reveal which form matched.
        matched = False
        for candidate in candidates:
            matched = hmac.compare_digest(
                row[1], candidate) or matched
        if not matched:
            return row[0], "mismatch"
    return row[0], "replay"


def _record_create_token(conn, user_id, token, dataset_id,
                         fingerprint, kind="builder",
                         source_id=None, result_name=None):
    conn.execute(
        "INSERT INTO builder_create_tokens "
        "(user_id, token_hash, dataset_id, created_at, "
        "fingerprint, kind, source_id, result_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, hashlib.sha256(token.encode()).hexdigest(),
         dataset_id,
         datetime.now(timezone.utc).isoformat(), fingerprint,
         kind, source_id, result_name),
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


def _token_key(token):
    # Only a hash is stored, so a leaked database cannot claim a pending contract.
    return hashlib.sha256(token.encode()).hexdigest()


def add_pending_contract(db_path, token, contract, expires_at, now, max_live):
    """Hold a checked contract until its owner signs up. Returns False when
    max_live unexpired records already exist."""
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM pending_contracts WHERE expires_at <= ?", (now,))
        live = conn.execute("SELECT COUNT(*) FROM pending_contracts").fetchone()[0]
        if live >= max_live:
            return False
        conn.execute(
            "INSERT INTO pending_contracts (token, contract_json, expires_at) VALUES (?, ?, ?)",
            (_token_key(token), json.dumps(contract), expires_at),
        )
        return True


def take_pending_contract(db_path, token, now):
    """One-time claim: delete the record and return its contract, or None
    when it is missing or expired."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "DELETE FROM pending_contracts WHERE token = ? RETURNING contract_json, expires_at",
            (_token_key(token),),
        ).fetchone()
    if row is None or row["expires_at"] <= now:
        return None
    return json.loads(row["contract_json"])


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


def _owned_dataset(conn, dataset_id, user_id):
    return conn.execute(
        "SELECT id, user_id, name, contract_json, workspace_id,"
        " current_contract_version_id, pattern_blocked, ack_aggregate_cap,"
        " ack_aggregate_deviation_cap, archived_at"
        " FROM datasets"
        " WHERE id = ? AND user_id = ?",
        (dataset_id, user_id),
    ).fetchone()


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


# --- Expected group lists: populate and rename review -------------------
#
# Named expected lists live in the contract JSON, so they version,
# clone, export, and reactivate acknowledgements with the contract.
# The helpers below read the latest run's retained source text:
# populate offers its distinct group values for the builder, and
# rename review pairs a missing expected group with a look-alike
# arrival for the owner to accept or ignore. Nothing auto-applies.
#
# Rename lifecycle state lives beside the contract, not in it: a
# dismissal is bound to the contract version it was made under, so
# any contract or list change (a new version) lets the suggestion
# return; an accept-both transition keeps the old and new names in
# the list for a chosen number of deliveries or days, either name
# satisfies presence while it runs, and the old name drops
# automatically at the end with an audit entry and an alert.

MAX_RENAME_TRANSITION_DELIVERIES = 100
MAX_RENAME_TRANSITION_DAYS = 365


def _init_group_rename_lifecycle(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS group_rename_dismissals (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            contract_version_id INTEGER,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            expected TEXT NOT NULL,
            arrived TEXT NOT NULL,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (dataset_id, contract_version_id, list_name,
                    rule_index, expected, arrived)
        );
        CREATE TABLE IF NOT EXISTS group_rename_transitions (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            list_name TEXT NOT NULL DEFAULT '',
            rule_index INTEGER NOT NULL DEFAULT -1,
            group_by TEXT NOT NULL,
            old_value TEXT NOT NULL,
            new_value TEXT NOT NULL,
            remaining_deliveries INTEGER,
            expires_at TEXT,
            contract_version_id INTEGER,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            completed_at TEXT,
            completion_reason TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_rename_dismissals_dataset
            ON group_rename_dismissals (dataset_id, contract_version_id);
        CREATE INDEX IF NOT EXISTS idx_rename_transitions_dataset
            ON group_rename_transitions (dataset_id, completed_at);
        """
    )


def _latest_run_source(conn, dataset_id):
    """(run_id, source_text, created_at) of the latest run.

    (None, None, None) when there is no run or it kept no source.
    """
    row = conn.execute(
        "SELECT id, source_csv_text, created_at FROM runs"
        " WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if row is None or row["source_csv_text"] is None:
        return None, None, None
    return row["id"], row["source_csv_text"], row["created_at"]


def _latest_run_row(conn, dataset_id):
    return conn.execute(
        "SELECT id, filename, score, errors, warnings,"
        " acknowledged_warnings, total_rows, checks_run, created_at,"
        " source_csv_text FROM runs WHERE dataset_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()


@engine.validation_job
def dry_run_latest(db_path, dataset_id, contract):
    """Preview an edited contract against the latest delivery.

    Validates in memory under the same gate as a real run and
    writes nothing: no run, no version, no alert, no
    acknowledgement claim or reactivation. Returns a dict with
    state "ok" (preview result plus the latest run's actual
    result), "no_run", or "source_missing" when the latest run
    kept no source text (purged or never retained). Preview
    warnings count every warning, because saving a changed
    contract reactivates acknowledgements; active rename
    transitions still let either name satisfy presence.
    """
    with _connect(db_path) as conn:
        row = _latest_run_row(conn, dataset_id)
        if row is None:
            return {"state": "no_run"}
        actual = {
            "run_id": row["id"],
            "filename": row["filename"],
            "score": row["score"],
            "errors": row["errors"],
            "warnings": row["warnings"],
            "acknowledged_warnings": row["acknowledged_warnings"],
            "total_rows": row["total_rows"],
            "checks_run": row["checks_run"],
            "created_at": row["created_at"],
        }
        text = row["source_csv_text"]
        if text is None:
            return {"state": "source_missing", "actual": actual}
    rows = engine.parse_csv_text(text)
    result = engine.validate(
        rows,
        contract,
        group_aliases=active_group_aliases(db_path, dataset_id),
    )
    summary = result.get("summary", {})
    preview = {
        "score": result["score"],
        "passed": result["passed"],
        "errors": summary.get("errors", 0),
        "warnings": summary.get("warnings", 0),
        "total_rows": result["total_rows"],
        "checks_run": result["checks_run"],
        "top_groups": (result.get("violations_summary") or [])[:5],
    }
    return {"state": "ok", "actual": actual, "preview": preview}


def _contract_headers(contract, rows):
    """Contract column name to arrived file header (alias resolved)."""
    arrived = set(rows[0]) if rows else set()
    headers = {}
    for column in (contract or {}).get("columns", []):
        if not isinstance(column, dict) or not column.get("name"):
            continue
        name = column["name"]
        if name in arrived:
            headers[name] = name
            continue
        headers[name] = next(
            (
                alias
                for alias in column.get("aliases") or []
                if alias in arrived
            ),
            None,
        )
    return headers


def latest_group_values(db_path, dataset_id, contract):
    """Distinct group values from the latest delivery, per group column.

    Returns {group_by: {"values": [...], "total": n, "run_id": id}}
    for each column a grouped rule groups by. Values are sorted,
    blank and type-invalid cells excluded, capped at the expected
    list cap with the true total disclosed so truncation never
    looks complete. Empty when the latest run kept no source text.
    The builder fills a list from this for owner review; nothing
    is saved until the owner submits the contract form.
    """
    group_columns = []
    for rule in (contract or {}).get("cross_rules") or []:
        if (
            isinstance(rule, dict)
            and rule.get("kind") in engine.GROUP_KINDS
            and rule.get("group_by")
            and rule["group_by"] not in group_columns
        ):
            group_columns.append(rule["group_by"])
    if not group_columns:
        return {}
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
    if text is None:
        return {}
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return {}
    headers = _contract_headers(contract, rows)
    columns = {
        column["name"]: column
        for column in (contract or {}).get("columns", [])
        if isinstance(column, dict) and column.get("name")
    }
    result = {}
    for group_by in group_columns:
        header = headers.get(group_by)
        column = columns.get(group_by)
        if header is None or column is None:
            continue
        values = {
            row.get(header, "")
            for row in rows
            if row.get(header, "")
            and engine.type_is_valid(
                row.get(header, ""),
                column.get("type", "string"),
                column.get("date_format"),
            )
        }
        ordered = sorted(values)
        result[group_by] = {
            "values": ordered[:engine.MAX_EXPECTED_GROUPS],
            "total": len(ordered),
            "run_id": run_id,
            "run_created_at": created_at,
        }
    return result


def group_rename_suggestions(
    db_path, dataset_id, contract, contract_version_id=None
):
    """Likely group renames on the latest run, for owner review.

    Returns [{list_name, rule_index, group_by, expected, arrived,
    run_id, run_created_at, rule_count, contract_version_id}].
    Only suggestions already proven acceptable (the renamed
    contract validates whole) are offered, so the button never
    dead-ends. Dismissed pairs stay hidden until the contract or
    list changes (a new contract version). Empty when the latest
    run kept no source text.
    """
    with _connect(db_path) as conn:
        run_id, text, created_at = _latest_run_source(conn, dataset_id)
        if contract_version_id is None:
            row = conn.execute(
                "SELECT current_contract_version_id FROM datasets"
                " WHERE id = ?",
                (dataset_id,),
            ).fetchone()
            contract_version_id = (
                row["current_contract_version_id"] if row else None
            )
        dismissed = {
            (
                row["list_name"],
                row["rule_index"],
                row["expected"],
                row["arrived"],
            )
            for row in conn.execute(
                "SELECT list_name, rule_index, expected, arrived"
                " FROM group_rename_dismissals"
                " WHERE dataset_id = ?"
                " AND contract_version_id IS ?",
                (dataset_id, contract_version_id),
            ).fetchall()
        }
    if text is None:
        return []
    try:
        rows = engine.parse_csv_text(text)
    except ValueError:
        return []
    headers = _contract_headers(contract, rows)
    rules = (contract or {}).get("cross_rules") or []
    suggestions = []
    for suggestion in engine.expected_group_renames(
        contract, rows, headers
    ):
        if (
            suggestion["list_name"] or "",
            -1 if suggestion["list_name"] else suggestion["rule_index"],
            suggestion["expected"],
            suggestion["arrived"],
        ) in dismissed:
            continue
        if suggestion["list_name"]:
            rule_count = sum(
                1
                for rule in rules
                if isinstance(rule, dict)
                and rule.get("expected_list")
                == suggestion["list_name"]
            )
        else:
            rule_count = 1
        # Prove acceptance would succeed before offering it: the
        # arrived value must fit every rule reading the list.
        mutated = json.loads(json.dumps(contract))
        if suggestion["list_name"]:
            values = mutated["expected_lists"][
                suggestion["list_name"]
            ]
            mutated["expected_lists"][suggestion["list_name"]] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in values
            ]
        else:
            rule = mutated["cross_rules"][suggestion["rule_index"]]
            rule["expected_groups"] = [
                suggestion["arrived"]
                if value == suggestion["expected"]
                else value
                for value in rule.get("expected_groups") or []
            ]
        try:
            engine.validate_contract(mutated)
        except ValueError:
            continue
        suggestions.append(
            {
                **suggestion,
                "run_id": run_id,
                "run_created_at": created_at,
                "rule_count": rule_count,
                "contract_version_id": contract_version_id,
            }
        )
    return suggestions


def accept_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
    transition_deliveries=None, transition_days=None,
):
    """Accept a suggested group rename as a new contract version.

    Replaces the expected value with the arrived one in the named
    list (or the rule's embedded list), so every rule reading that
    list follows. With transition_deliveries or transition_days,
    both names stay in the list for that span instead: either name
    satisfies presence while the transition runs, then the old
    name drops automatically (see record_group_rename_delivery
    and expire_group_rename_transitions). Guards: owner only, the
    rename must still be a current suggestion on the latest run
    (no arbitrary edits through this route, no stale page), the
    new value must fit the contract (allowed lists, filters, caps
    revalidated whole). Audit metadata carries counts and version
    numbers only, never the values. Returns (new_version_no,
    None) or (None, error).
    """
    if transition_deliveries is not None and transition_days is not None:
        return None, (
            "Pick one transition span: a number of deliveries or "
            "a number of days, not both."
        )
    if transition_deliveries is not None and not (
        isinstance(transition_deliveries, int)
        and not isinstance(transition_deliveries, bool)
        and 1 <= transition_deliveries
        <= MAX_RENAME_TRANSITION_DELIVERIES
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DELIVERIES} deliveries."
        )
    if transition_days is not None and not (
        isinstance(transition_days, int)
        and not isinstance(transition_days, bool)
        and 1 <= transition_days <= MAX_RENAME_TRANSITION_DAYS
    ):
        return None, (
            "A rename transition lasts 1 to "
            f"{MAX_RENAME_TRANSITION_DAYS} days."
        )
    transition = (
        transition_deliveries is not None or transition_days is not None
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        if (
            contract_version_id is not None
            and row["current_contract_version_id"]
            != contract_version_id
        ):
            return None, (
                "The contract changed since this suggestion. "
                "Review the current suggestions."
            )
        latest_id, text, _created = _latest_run_source(conn, dataset_id)
        if text is None or (run_id is not None and run_id != latest_id):
            return None, (
                "A newer run has arrived since this suggestion. "
                "Review the latest run before accepting renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        current = engine.expected_group_renames(contract, rows, headers)
        match = next(
            (
                suggestion
                for suggestion in current
                if suggestion["expected"] == expected
                and suggestion["arrived"] == arrived
                and (
                    suggestion["list_name"] == list_name
                    if list_name
                    else suggestion["list_name"] is None
                    and suggestion["rule_index"] == rule_index
                )
            ),
            None,
        )
        if match is None:
            return None, (
                "That rename is no longer suggested by the latest "
                "run. Review the current suggestions."
            )
        if list_name:
            values = (contract.get("expected_lists") or {}).get(
                list_name
            )
            if not isinstance(values, list) or expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            contract["expected_lists"][list_name] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(contract["expected_lists"][list_name])
        else:
            rules = contract.get("cross_rules") or []
            if not 0 <= rule_index < len(rules):
                return None, "That rule has changed."
            values = rules[rule_index].get("expected_groups") or []
            if expected not in values:
                return None, "That expected list has changed."
            if arrived in values:
                return None, "That group is already in the list."
            rules[rule_index]["expected_groups"] = (
                [*values, arrived]
                if transition
                else [
                    arrived if value == expected else value
                    for value in values
                ]
            )
            list_count = len(rules[rule_index]["expected_groups"])
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError as exc:
            return None, str(exc)
        prev_no = conn.execute(
            "SELECT MAX(version_no) FROM contract_versions"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()[0] or 0
        new_no = prev_no + 1
        contract_json = json.dumps(contract)
        version_id = conn.execute(
            "INSERT INTO contract_versions (dataset_id, version_no,"
            " contract_json, created_by_user_id, change_summary,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                new_no,
                contract_json,
                user_id,
                (
                    "Expected group rename transition started"
                    if transition
                    else "Expected group rename accepted"
                ),
                _utc_now(),
            ),
        ).lastrowid
        conn.execute(
            "UPDATE datasets SET contract_json = ?,"
            " current_contract_version_id = ? WHERE id = ?",
            (contract_json, version_id, dataset_id),
        )
        if transition:
            expires_at = (
                (
                    datetime.now(timezone.utc)
                    + timedelta(days=transition_days)
                ).isoformat()
                if transition_days is not None
                else None
            )
            conn.execute(
                "INSERT INTO group_rename_transitions"
                " (dataset_id, list_name, rule_index, group_by,"
                " old_value, new_value, remaining_deliveries,"
                " expires_at, contract_version_id,"
                " created_by_user_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dataset_id,
                    list_name or "",
                    -1 if list_name else rule_index,
                    match["group_by"],
                    expected,
                    arrived,
                    transition_deliveries,
                    expires_at,
                    version_id,
                    user_id,
                    _utc_now(),
                ),
            )
        _audit(
            conn,
            (
                "expected_group_rename_transition_started"
                if transition
                else "expected_group_renamed"
            ),
            (
                "Expected group rename transition started; "
                f"contract version {new_no} created"
                if transition
                else "Expected group rename accepted; contract "
                f"version {new_no} created"
            ),
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_version_no=prev_no,
            new_version_no=new_no,
            list_count=list_count,
            named_list=bool(list_name),
            transition_deliveries=transition_deliveries,
            transition_days=transition_days,
        )
        return new_no, None


def dismiss_group_rename(
    db_path, dataset_id, user_id, *, list_name, rule_index,
    expected, arrived, run_id=None, contract_version_id=None,
):
    """Dismiss a suggested group rename for this contract version.

    The pair stays hidden until the contract or list changes (a
    new contract version), then the suggestion can return. Same
    guards as accepting: owner only, still a current suggestion
    on the latest run, no stale page. Audited with counts and
    booleans only, never the values. Returns (True, None) or
    (None, error); dismissing twice is a quiet success.
    """
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        if (
            contract_version_id is not None
            and row["current_contract_version_id"]
            != contract_version_id
        ):
            return None, (
                "The contract changed since this suggestion. "
                "Review the current suggestions."
            )
        latest_id, text, _created = _latest_run_source(conn, dataset_id)
        if text is None or (run_id is not None and run_id != latest_id):
            return None, (
                "A newer run has arrived since this suggestion. "
                "Review the latest run before dismissing renames."
            )
        contract = json.loads(row["contract_json"])
        try:
            rows = engine.parse_csv_text(text)
        except ValueError:
            rows = []
        headers = _contract_headers(contract, rows)
        match = next(
            (
                suggestion
                for suggestion in engine.expected_group_renames(
                    contract, rows, headers
                )
                if suggestion["expected"] == expected
                and suggestion["arrived"] == arrived
                and (
                    suggestion["list_name"] == list_name
                    if list_name
                    else suggestion["list_name"] is None
                    and suggestion["rule_index"] == rule_index
                )
            ),
            None,
        )
        if match is None:
            return None, (
                "That rename is no longer suggested by the latest "
                "run. Review the current suggestions."
            )
        cur = conn.execute(
            "INSERT OR IGNORE INTO group_rename_dismissals"
            " (dataset_id, contract_version_id, list_name,"
            " rule_index, group_by, expected, arrived,"
            " created_by_user_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                list_name or "",
                -1 if list_name else rule_index,
                match["group_by"],
                expected,
                arrived,
                user_id,
                _utc_now(),
            ),
        )
        if cur.rowcount:
            _audit(
                conn,
                "expected_group_rename_dismissed",
                "Expected group rename suggestion dismissed",
                user_id,
                row["workspace_id"],
                dataset_id,
                named_list=bool(list_name),
            )
        return True, None


def list_group_rename_transitions(db_path, dataset_id):
    """Active accept-both transitions for the dataset page."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, list_name, rule_index, group_by, old_value,"
            " new_value, remaining_deliveries, expires_at, created_at"
            " FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " ORDER BY id",
            (dataset_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def active_group_aliases(db_path, dataset_id):
    """Presence aliases from active rename transitions.

    Each alias lets either the old or the new name satisfy the
    expected-group presence check for the rules reading that
    list, while both names stay listed (so strict mode flags
    neither). Engine.validate applies an alias only when both
    names are in the rule's expected list.
    """
    return [
        {
            "list_name": row["list_name"] or None,
            "rule_index": row["rule_index"],
            "group_by": row["group_by"],
            "old": row["old_value"],
            "new": row["new_value"],
        }
        for row in list_group_rename_transitions(db_path, dataset_id)
    ]


def _complete_group_rename_transition(conn, transition, reason):
    """Drop the old name at the end of a transition.

    Runs inside the caller's transaction. Returns a completion
    dict for alert dispatch, or None when the transition was
    already completed. When the list no longer holds both names
    the transition is superseded and nothing changes; when the
    drop would break the contract the transition ends blocked
    and the owner is alerted to edit the list by hand. Audit
    metadata carries counts and version numbers only.
    """
    row = conn.execute(
        "SELECT d.*, u.id AS owner_id FROM datasets d"
        " JOIN users u ON u.id = d.user_id WHERE d.id = ?",
        (transition["dataset_id"],),
    ).fetchone()
    if row is None:
        return None
    contract = json.loads(row["contract_json"])
    list_name = transition["list_name"] or None
    if list_name:
        values = (contract.get("expected_lists") or {}).get(list_name)
    else:
        rules = contract.get("cross_rules") or []
        index = transition["rule_index"]
        values = (
            rules[index].get("expected_groups")
            if 0 <= index < len(rules)
            and isinstance(rules[index], dict)
            else None
        )
    old = transition["old_value"]
    new = transition["new_value"]
    dropped = False
    blocked = False
    new_no = None
    if (
        isinstance(values, list)
        and old in values
        and new in values
    ):
        kept = [value for value in values if value != old]
        if list_name:
            contract["expected_lists"][list_name] = kept
        else:
            contract["cross_rules"][transition["rule_index"]][
                "expected_groups"
            ] = kept
        try:
            engine.validate_contract(contract, name=row["name"])
        except ValueError:
            blocked = True
        else:
            prev_no = conn.execute(
                "SELECT MAX(version_no) FROM contract_versions"
                " WHERE dataset_id = ?",
                (transition["dataset_id"],),
            ).fetchone()[0] or 0
            new_no = prev_no + 1
            contract_json = json.dumps(contract)
            version_id = conn.execute(
                "INSERT INTO contract_versions (dataset_id,"
                " version_no, contract_json, created_by_user_id,"
                " change_summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    transition["dataset_id"],
                    new_no,
                    contract_json,
                    transition["created_by_user_id"],
                    "Expected group rename transition finished",
                    _utc_now(),
                ),
            ).lastrowid
            conn.execute(
                "UPDATE datasets SET contract_json = ?,"
                " current_contract_version_id = ? WHERE id = ?",
                (contract_json, version_id, transition["dataset_id"]),
            )
            dropped = True
    cur = conn.execute(
        "UPDATE group_rename_transitions SET completed_at = ?,"
        " completion_reason = ? WHERE id = ?"
        " AND completed_at IS NULL",
        (
            _utc_now(),
            "blocked" if blocked else reason,
            transition["id"],
        ),
    )
    if not cur.rowcount:
        return None
    _audit(
        conn,
        "expected_group_rename_transition_completed",
        "Expected group rename transition finished",
        transition["created_by_user_id"],
        row["workspace_id"],
        transition["dataset_id"],
        dropped=dropped,
        blocked=blocked,
        reason=reason,
        new_version_no=new_no,
        named_list=bool(list_name),
    )
    return {
        "id": transition["id"],
        "dataset_id": transition["dataset_id"],
        "dataset_name": row["name"],
        "dropped": dropped,
        "blocked": blocked,
        "reason": reason,
    }


def record_group_rename_delivery(db_path, dataset_id):
    """Count one delivery against delivery-based transitions.

    Called after a manual, API, or URL delivery is saved; the
    delivery that spends the last count still judged with both
    names, and the old name drops for the next one. Returns
    completion dicts for alert dispatch.
    """
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE dataset_id = ? AND completed_at IS NULL"
            " AND remaining_deliveries IS NOT NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
        for transition in rows:
            remaining = transition["remaining_deliveries"] - 1
            conn.execute(
                "UPDATE group_rename_transitions"
                " SET remaining_deliveries = ? WHERE id = ?",
                (max(remaining, 0), transition["id"]),
            )
            if remaining <= 0:
                done = _complete_group_rename_transition(
                    conn, dict(transition), "deliveries"
                )
                if done:
                    completed.append(done)
    return completed


def expire_group_rename_transitions(db_path, now=None):
    """Finish day-based transitions whose span has ended.

    Scheduler tick entry point. Returns completion dicts for
    alert dispatch.
    """
    now_iso = (
        now.isoformat()
        if isinstance(now, datetime)
        else now or _utc_now()
    )
    completed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM group_rename_transitions"
            " WHERE completed_at IS NULL AND expires_at IS NOT NULL"
            " AND expires_at <= ? ORDER BY id",
            (now_iso,),
        ).fetchall()
        for transition in rows:
            done = _complete_group_rename_transition(
                conn, dict(transition), "days"
            )
            if done:
                completed.append(done)
    return completed

# --- Warning acknowledgements -------------------------------------------
#
# The owner can acknowledge a warning group (column, rule, and
# optionally one exact value) so a known, accepted warning stops
# nagging: acknowledged warnings stay listed on run and share pages,
# marked acknowledged, but weigh zero in the score and stay out of
# the warnings count that drives badges, digest totals, and warning
# alerts. Every exclusion is disclosed with its own count.
#
# An acknowledgement is bound to the contract version it was made
# under: any contract change reactivates the warning, whatever the
# scope. Scopes: "next_delivery" applies to the next delivery
# (manual/API/URL run) and is then consumed; "days_30" expires
# after 30 days; "until_contract_change" lasts until the contract
# changes or the owner revokes it. Audit metadata carries ids,
# scope, and booleans only, never the value or the note.

ACK_SCOPES = ("next_delivery", "days_30", "until_contract_change")
MAX_ACTIVE_ACKNOWLEDGEMENTS = 100
MAX_ACK_NOTE = 500
# Growth guard: an acknowledgement covers the volume it was made
# for, not unbounded growth. The ceiling is the greater of twice
# the observed count or the observed count plus ten; warnings past
# the ceiling in one delivery count as unacknowledged for that run.
ACK_GROWTH_MULTIPLIER = 2
ACK_GROWTH_HEADROOM = 10
MAX_ACK_CEILING = 1_000_000
# Expiry alerts: warn this many days before expiry, and only alert
# on expiry or contract-change reactivation observed within this
# window, so pre-existing acknowledgements never flood on deploy.
ACK_EXPIRY_WARNING_DAYS = 3
ACK_ALERT_RECENT_DAYS = 7
# Near-ceiling indicator: flag an acknowledgement when the latest
# delivery matched at least this share of its ceiling, so the
# owner can raise it before growth starts counting again.
ACK_NEAR_CEILING_SHARE = 0.8
# Aggregate cap: per-group ceilings multiply, so total
# acknowledged warnings in one delivery are also capped per
# dataset. The owner can set the cap; unset, it derives from the
# active acknowledgements: the total volume the owner reviewed
# across active
# acknowledgements plus growth headroom (ten, or a quarter of
# the reviewed volume when that is larger, so a large book is
# not held to a flat ten). One acknowledgement
# therefore keeps its own ceiling, while many acknowledgements
# together cover about the reviewed volume, not the sum of every
# ceiling. Acknowledgements made before the growth guard carry
# no ceiling or observed volume; a dataset with only those has
# no derived cap until the owner sets one.
MAX_ACK_AGGREGATE_CAP = 100_000_000
# Deviation bound: acknowledging a numeric aggregate warning
# (sum, balance, total band, group sum) records how far the
# total sat from expected. A later delivery whose deviation
# exceeds the greater of twice the observed deviation or the
# observed deviation plus one unit is not acknowledged for
# that rule: a cent accepted is not a fortune accepted, and a
# shortfall accepted is not a surplus accepted either, so a
# sign flip counts again. A
# failure with no numeric deviation (blank or disagreeing
# total column, missing group) records an observed deviation
# of zero, so a later numeric deviation over one unit, or a
# later no-deviation failure under a numeric acknowledgement,
# resurfaces instead of hiding under a different failure mode.
ACK_DEVIATION_MULTIPLIER = 2
ACK_DEVIATION_FLOOR = Decimal("1")
MAX_ACK_DEVIATION_BOUND = Decimal("1000000000000000")
NUMERIC_AGGREGATE_RULES = frozenset((
    "sum_equals", "balance", "total_band", "group_sum_equals",
))
# Materiality: an owner-set percentage of the expected total as
# an alternative deviation bound; whichever bound is larger
# applies, so a bound set when totals were small does not
# strangle a book that legitimately grew, and the percentage
# never loosens below the recorded bound.
MAX_ACK_MATERIALITY_PERCENT = Decimal("1000")
# Legacy backfill: acknowledgements made before the growth and
# deviation guards keep no ceiling or bound until the next
# delivery after this ships, which records the observed volume
# and deviation and applies the standard guards from then on,
# with an owner alert and audit entry. The owner can set
# explicit values before that delivery instead. The delivery
# that backfills is judged under the old unlimited terms; the
# guard never tightens silently or retroactively.
# Matched-volume history kept per acknowledgement; the dataset
# page shows the last five deliveries as plain numbers.
ACK_MATCHED_HISTORY_KEEP = 50
ACK_MATCHED_TREND_SHOW = 5
ACK_SNAPSHOT_HISTORY_SHOW = 20
ACK_SNAPSHOT_HISTORY_KEEP = 200
# Provisional backfill: guards recorded from a delivery stay
# provisional for this many days. The owner can confirm them,
# adjust them to explicit values, or roll back to unlimited;
# silence auto-confirms with an alert, so a limit learned from
# one anomalous file is never the final word without a chance
# to object.
ACK_BACKFILL_PROVISIONAL_DAYS = 14
# Forced review: a legacy acknowledgement on a scheduled-only
# dataset (enabled schedule, no source URL, so only scheduled
# re-checks of the stored file run) never meets a real
# delivery to backfill from. It gets a review deadline this
# many days out, a warning this many days before, and pauses
# at the deadline until the owner sets explicit limits or a
# real delivery backfills it.
ACK_REVIEW_DEADLINE_DAYS = 30
ACK_REVIEW_WARNING_DAYS = 7
# Cadence scaling: a monthly or quarterly dataset must not
# auto-confirm provisional limits, or pause a legacy
# acknowledgement, before a second delivery can prove them.
# Both windows scale to twice the median delivery interval
# plus three days, floored at the fixed windows above and
# capped so silence still resolves in bounded time.
ACK_PROVISIONAL_MAX_DAYS = 120
ACK_REVIEW_MAX_DAYS = 180
ACK_CADENCE_HEADROOM_DAYS = 3
MAX_EXPECTED_INTERVAL_DAYS = 365


def ack_window_days(interval_days, floor_days, cap_days):
    """Review window for a delivery interval in days (float or
    None): max(floor, ceil(2 * interval + 3)), capped."""
    if interval_days is None:
        return floor_days
    scaled = math.ceil(
        2 * interval_days + ACK_CADENCE_HEADROOM_DAYS
    )
    return min(cap_days, max(floor_days, scaled))


def dataset_delivery_interval_days(db_path, dataset_id):
    """Median gap in days between real deliveries, or the
    owner-stated expected interval when history is too thin
    (fewer than two deliveries). Returns (days_or_None,
    basis) where basis is "history", "setting", or None.
    Scheduled re-checks never count as deliveries."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT created_at FROM runs"
            " WHERE dataset_id = ?"
            " AND source IN ('manual', 'api', 'url')"
            " AND total_rows > 0"
            " ORDER BY created_at DESC, id DESC LIMIT 60",
            (dataset_id,),
        ).fetchall()
        setting = conn.execute(
            "SELECT expected_interval_days FROM dataset_settings"
            " WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()
    stamps = []
    for row in rows:
        try:
            stamps.append(datetime.fromisoformat(row[0]))
        except (TypeError, ValueError):
            continue
    # One delivery day counts once: a correction burst on one
    # day, or several uploads in a day, must not collapse the
    # measured interval toward zero.
    days = sorted({stamp.date() for stamp in stamps})[-30:]
    gaps = [
        (later - earlier).days
        for earlier, later in zip(days, days[1:])
        if later > earlier
    ]
    if gaps:
        return statistics.median(gaps), "history"
    if setting is not None and setting[0]:
        return float(setting[0]), "setting"
    return None, None


def ack_cadence_windows(db_path, dataset_id):
    """Provisional and forced-review window lengths in days
    for a dataset, with the interval they came from, for
    disclosure on the dataset page."""
    interval, basis = dataset_delivery_interval_days(
        db_path, dataset_id
    )
    provisional = ack_window_days(
        interval,
        ACK_BACKFILL_PROVISIONAL_DAYS,
        ACK_PROVISIONAL_MAX_DAYS,
    )
    review = ack_window_days(
        interval,
        ACK_REVIEW_DEADLINE_DAYS,
        ACK_REVIEW_MAX_DAYS,
    )
    return {
        "interval_days": interval,
        "basis": basis,
        "provisional_days": provisional,
        "review_days": review,
        "provisional_capped": (
            provisional >= ACK_PROVISIONAL_MAX_DAYS
        ),
        "review_capped": review >= ACK_REVIEW_MAX_DAYS,
        "floored": (
            provisional <= ACK_BACKFILL_PROVISIONAL_DAYS
            and review <= ACK_REVIEW_DEADLINE_DAYS
        ),
    }


def cadence_basis_snapshot(windows, kind, now=None):
    """JSON-able snapshot of the cadence basis behind one
    operative date. kind is "provisional" or "review".
    basis is "history" (median delivery interval), "setting"
    (owner-stated expected interval), or "thin" (history too
    thin, floor window). capped/floored say whether the cap
    or floor, rather than cadence, set the window."""
    window = windows[f"{kind}_days"]
    floor = (
        ACK_BACKFILL_PROVISIONAL_DAYS
        if kind == "provisional"
        else ACK_REVIEW_DEADLINE_DAYS
    )
    cap = (
        ACK_PROVISIONAL_MAX_DAYS
        if kind == "provisional"
        else ACK_REVIEW_MAX_DAYS
    )
    interval = windows.get("interval_days")
    return {
        "basis": windows.get("basis") or "thin",
        "interval_days": interval,
        "window_days": window,
        "capped": bool(interval is not None and window >= cap),
        "floored": bool(window <= floor),
        "set_at": (now or datetime.now(timezone.utc)).isoformat(),
    }


def _parse_cadence_basis(raw):
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def ack_near_ceiling(ack):
    ceiling = ack.get("ceiling")
    matched = ack.get("last_matched_count")
    return bool(
        ceiling
        and matched is not None
        and matched >= ACK_NEAR_CEILING_SHARE * ceiling
    )


def ack_ceiling_for(observed_count):
    return max(
        ACK_GROWTH_MULTIPLIER * observed_count,
        observed_count + ACK_GROWTH_HEADROOM,
    )


def _decimal_or_none(value):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _decimal_text(number):
    if not number:
        return "0"
    return format(number.normalize(), "f")


def ack_deviation_bound_for(observed_deviation):
    return max(
        ACK_DEVIATION_MULTIPLIER * observed_deviation,
        observed_deviation + ACK_DEVIATION_FLOOR,
    )


def _parse_deviation_bounds_by_group(raw):
    """{group: (observed Decimal, bound Decimal)} from stored
    JSON, or {} when absent or unreadable. Unreadable storage
    falls back to the whole-rule bound, never to no bound."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for group, entry in data.items():
        if not isinstance(entry, dict):
            continue
        observed = _decimal_or_none(entry.get("observed"))
        bound = _decimal_or_none(entry.get("bound"))
        if observed is not None and bound is not None:
            result[str(group)] = (observed, bound)
    return result


def _deviation_bounds_by_group_text(bounds):
    return json.dumps({
        group: {
            "observed": _decimal_text(observed),
            "bound": _decimal_text(bound),
        }
        for group, (observed, bound) in sorted(bounds.items())
    })


def ack_aggregate_cap_for(owner_cap, acknowledgements):
    """Effective dataset aggregate cap for one delivery.

    An owner-set cap wins and bounds every acknowledgement,
    legacy ones included. Unset, the cap derives from the
    acknowledgements in force (see MAX_ACK_AGGREGATE_CAP note):
    total observed volume plus headroom (ten, or a quarter of
    the reviewed volume), so one large ceiling cannot fund
    growth in other acknowledgements. A single acknowledgement
    keeps its own ceiling. None means no aggregate cap
    applies, which happens when no acknowledgement is in force
    or any in force predates the growth guard: a derived cap
    never silently bounds a legacy acknowledgement that was
    promised unlimited, so bounding a mixed set is the owner's
    explicit cap.
    """
    if owner_cap is not None:
        return owner_cap
    if not acknowledgements:
        return None
    if any(
        ack.get("ceiling") is None
        or ack.get("observed_count") is None
        for ack in acknowledgements
    ):
        return None
    reviewed = sum(
        ack["observed_count"] for ack in acknowledgements
    )
    headroom = max(ACK_GROWTH_HEADROOM, reviewed // 4)
    derived = reviewed + headroom
    if len(acknowledgements) == 1:
        derived = max(derived, acknowledgements[0]["ceiling"])
    return derived


def ack_is_legacy(ack):
    """True while an acknowledgement still lacks a guard it
    should carry: no ceiling or observed volume, or a numeric
    aggregate rule with no deviation bound. A rolled-back
    acknowledgement is legacy by the owner's explicit choice
    and is excluded by callers that would re-record guards."""
    return (
        ack.get("ceiling") is None
        or ack.get("observed_count") is None
        or (
            ack.get("rule") in NUMERIC_AGGREGATE_RULES
            and ack.get("deviation_bound") is None
        )
    )


def ack_review_paused(ack, now_iso):
    """True when a forced-review deadline has passed and the
    acknowledgement is still legacy: it pauses on scheduled
    re-checks until explicit limits or a real delivery."""
    deadline = ack.get("review_deadline_at")
    return bool(
        deadline
        and deadline <= now_iso
        and ack_is_legacy(ack)
    )


def ack_aggregate_deviation_cap_for(owner_cap, acknowledgements):
    """Effective dataset cap on total acknowledged absolute
    deviation in one delivery, as a Decimal or None.

    An owner-set cap wins and bounds every numeric aggregate
    acknowledgement, legacy ones included. Unset, the cap
    derives from the deviation bounds in force: four fifths
    of their total across several acknowledgements, so the
    total budget is below the sum of individual maxima and
    the cap can actually bind when every acknowledgement is
    near its bound at once. A
    whole-rule group-sum acknowledgement contributes the sum
    of its per-group bounds. One acknowledgement keeps its own
    bound. None means no cap applies: no numeric aggregate
    acknowledgement is in force, or one predates the deviation
    guard, so a derived cap never silently bounds a legacy
    acknowledgement promised unlimited.
    """
    parsed_owner = _decimal_or_none(owner_cap)
    if parsed_owner is not None:
        return parsed_owner
    numeric = [
        ack for ack in acknowledgements
        if ack.get("rule") in NUMERIC_AGGREGATE_RULES
    ]
    if not numeric:
        return None
    if any(
        _decimal_or_none(ack.get("deviation_bound")) is None
        for ack in numeric
    ):
        return None
    if any(
        _decimal_or_none(ack.get("materiality_percent"))
        is not None
        for ack in numeric
    ):
        # A materiality percentage widens a bound by the
        # expected total, which varies per delivery, so no
        # fixed derived cap can honor it; bounding that set
        # takes an owner-set cap.
        return None
    total = Decimal(0)
    for ack in numeric:
        per_group = _parse_deviation_bounds_by_group(
            ack.get("deviation_bounds_by_group")
        )
        if per_group:
            total += sum(
                (bound for _observed, bound in per_group.values()),
                Decimal(0),
            )
        else:
            total += _decimal_or_none(ack["deviation_bound"])
    if len(numeric) == 1:
        # One acknowledgement keeps its own bound (or the sum
        # of its per-group bounds); the aggregate budget only
        # shares across several acknowledgements.
        return total
    with localcontext() as context:
        context.prec = 60
        return total * Decimal(4) / Decimal(5)
_ACK_RULE_TO_SEVERITY_KIND = {
    "required": "required",
    "type": "type",
    "range": "range",
    "pattern": "pattern",
    "allowed": "allowed",
    "unique": "unique",
    "missing_column": "missing",
}


def _init_warning_acknowledgements(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS warning_acknowledgements (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL,
            contract_version_id INTEGER,
            column_name TEXT NOT NULL,
            rule TEXT NOT NULL,
            value TEXT,
            note TEXT,
            scope TEXT NOT NULL,
            expires_at TEXT,
            consumed_at TEXT,
            consumed_run_id INTEGER,
            revoked_at TEXT,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_warning_acks_dataset
            ON warning_acknowledgements (dataset_id, id);
        """
    )
    # Growth guard volume and one-shot alert markers. Legacy
    # acknowledgements keep NULL observed_count and ceiling, which
    # means no growth guard: they were made without a volume, so
    # they keep covering the group until they end another way.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "observed_count", "INTEGER"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "ceiling", "INTEGER"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "expiry_alerted_at", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "expired_alerted_at", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "reactivated_alerted_at",
        "TEXT",
    )
    # Per-group scope for grouped rules: group_value names the one
    # group covered (column_name holds the group-by column); NULL
    # covers the whole rule as before. Latest matched volume
    # drives the near-ceiling indicator.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "group_value", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "last_matched_count",
        "INTEGER",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "last_matched_run_id",
        "INTEGER",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "rule_fingerprint", "TEXT"
    )
    # Deviation bound for numeric aggregate rules, stored as
    # exact decimal text. Legacy acknowledgements keep NULL,
    # which means no deviation guard.
    _add_column_if_missing(
        conn, "warning_acknowledgements", "observed_deviation", "TEXT"
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "deviation_bound", "TEXT"
    )
    # Per-group deviation bounds for a whole-rule group-sum
    # acknowledgement, JSON {group: {observed, bound}} as exact
    # decimal text, so one group's accepted deviation never
    # funds another group's. Groups absent from the map get the
    # floor bound only. Materiality is an owner-set percentage
    # of the expected total. backfilled_at marks a legacy
    # acknowledgement whose guards were recorded from a later
    # delivery instead of at creation.
    _add_column_if_missing(
        conn, "warning_acknowledgements",
        "deviation_bounds_by_group", "TEXT",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements",
        "materiality_percent", "TEXT",
    )
    _add_column_if_missing(
        conn, "warning_acknowledgements", "backfilled_at", "TEXT"
    )
    # Provisional backfill lifecycle: recorded guards are
    # provisional until backfill_provisional_until; confirming
    # or adjusting stamps backfill_confirmed_at, rolling back
    # stamps backfill_declined_at and restores unlimited terms
    # by the owner's explicit choice, so later deliveries do
    # not silently re-record what the owner rejected.
    for column in (
        "backfill_provisional_until",
        "backfill_confirmed_at",
        "backfill_declined_at",
        # Forced-review deadline for legacy acknowledgements
        # on scheduled-only datasets, with one-shot alert
        # markers for the warning and the pause.
        "review_deadline_at",
        "review_warned_at",
        "review_paused_alerted_at",
        # One owner snooze per review deadline, with the reason
        # recorded; cleared when a fresh deadline is set.
        "review_snoozed_at",
        "review_snooze_reason",
    ):
        _add_column_if_missing(
            conn, "warning_acknowledgements", column, "TEXT"
        )
    # Cadence basis snapshots: the interval, basis, window,
    # and cap/floor state in force when each operative date
    # was set, as JSON, so the dataset page can show why the
    # date is what it is even after cadence moves.
    # last_refill_at records when this acknowledgement last
    # received refill credit, so refill priority rotates to
    # the least recently credited; never-credited
    # acknowledgements queue by creation time, so a stream
    # of new acknowledgements cannot starve credited ones
    # or jump the queue by being recreated.
    for column, kind in (
        ("provisional_basis", "TEXT"),
        ("review_basis", "TEXT"),
        ("last_refill_at", "TEXT"),
    ):
        _add_column_if_missing(
            conn, "warning_acknowledgements", column, kind
        )
    # Matched volume per delivery, for the near-ceiling trend.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ack_matched_history (
            id INTEGER PRIMARY KEY,
            acknowledgement_id INTEGER NOT NULL,
            run_id INTEGER NOT NULL,
            matched_count INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ack_matched_history_ack
            ON ack_matched_history (acknowledgement_id, id);
        -- Append-only cadence snapshot history: every basis
        -- snapshot stamped or cleared, kept after the operative
        -- date and its snapshot clear, so why a date was what
        -- it was stays answerable. Basis, window, dates, and
        -- event only; never acknowledged values or group
        -- names.
        CREATE TABLE IF NOT EXISTS ack_snapshot_history (
            id INTEGER PRIMARY KEY,
            acknowledgement_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            event TEXT NOT NULL,
            basis_json TEXT,
            window_days INTEGER,
            operative_date TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ack_snapshot_history_ack
            ON ack_snapshot_history (acknowledgement_id, id);
        """)
    # Genesis: acknowledgements whose snapshot predates the
    # history table get one opening row stamped with the
    # snapshot's own set_at, so history does not look
    # complete while beginning mid-life. Idempotent.
    for kind, column, event in (
        ("provisional", "provisional_basis",
         "provisional_recorded"),
        ("review", "review_basis", "review_deadline_set"),
    ):
        for row in conn.execute(
            f"SELECT id, {column} AS basis"
            " FROM warning_acknowledgements"
            f" WHERE {column} IS NOT NULL"
            " AND id NOT IN (SELECT acknowledgement_id"
            "  FROM ack_snapshot_history WHERE kind = ?)",
            (kind,),
        ).fetchall():
            basis = _parse_cadence_basis(row["basis"])
            if not basis:
                continue
            _record_snapshot_history(
                conn, row["id"], kind, event, basis, None,
                basis.get("set_at") or _utc_now(),
            )
    # Persisted refill queue time per rule identity, so the
    # slot clock is monotonic: removing, expiring, or revoking
    # the newest member cannot restore an older queue time,
    # and a reactivated member rejoins at the slot stamp.
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ack_refill_slots (
            dataset_id INTEGER NOT NULL,
            column_name TEXT NOT NULL,
            rule TEXT NOT NULL,
            queue_time TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (dataset_id, column_name, rule)
        );
        """)
    conn.execute(
        "INSERT INTO ack_refill_slots"
        " (dataset_id, column_name, rule, queue_time, updated_at)"
        " SELECT dataset_id, column_name, rule,"
        " MAX(last_refill_at), MAX(last_refill_at)"
        " FROM warning_acknowledgements"
        " WHERE last_refill_at IS NOT NULL"
        " GROUP BY dataset_id, column_name, rule"
        " ON CONFLICT (dataset_id, column_name, rule) DO UPDATE"
        " SET queue_time = max(queue_time, excluded.queue_time),"
        " updated_at = max(updated_at, excluded.updated_at)"
    )


def _ack_status(row, current_version_id, now_iso):
    if row["revoked_at"]:
        return "revoked"
    if row["consumed_at"]:
        return "used"
    if row["contract_version_id"] != current_version_id:
        return "contract changed"
    if row["expires_at"] and row["expires_at"] <= now_iso:
        return "expired"
    return "active"


def _ack_is_active(row, current_version_id, now_iso):
    return _ack_status(row, current_version_id, now_iso) == "active"


def _cross_rule_attributed_columns(rule):
    """Columns a rule's violations can be attributed to. Whole-file
    row-count rules attribute to no column (stored as empty). A
    sum-to-total-column rule attributes its blank/disagreeing total
    violations to the total column, the rest to the summed column."""
    kind = rule.get("kind")
    if kind == "date_order":
        return {rule.get("right")}
    if kind == "compare":
        return {rule.get("left")}
    if kind == "product":
        return {rule.get("result")}
    if kind in ("required_if", "total_band"):
        return {rule.get("column")}
    if kind == "balance":
        return {rule.get("left")}
    if kind == "group_count_band":
        return {rule.get("group_by")}
    if kind == "group_unique":
        # Row repeats attribute to the value column; missing or
        # unlisted expected groups attribute to the group column.
        return {rule.get("column"), rule.get("group_by")}
    if kind in ("sum_equals", "group_sum_equals"):
        columns = {rule.get("column")}
        if rule.get("expected_column"):
            columns.add(rule["expected_column"])
        if kind == "group_sum_equals":
            columns.add(rule.get("group_by"))
        return columns
    if kind == "row_count_band":
        return {""}
    return set()


def _warning_group_is_acknowledgeable(contract, column_name, rule):
    """True when (column, rule) can produce warnings under the
    current contract: a column rule whose effective severity is
    warning, or a warning cross-field rule attributed to the column.
    Errors cannot be acknowledged; fix the contract or the file."""
    if rule in engine.CROSS_RULE_KINDS:
        return any(
            isinstance(cross, dict)
            and cross.get("kind") == rule
            and cross.get("severity") == "warning"
            and column_name in _cross_rule_attributed_columns(cross)
            for cross in contract.get("cross_rules") or []
        )
    kind = _ACK_RULE_TO_SEVERITY_KIND.get(rule)
    if kind is None:
        return False
    for column in contract.get("columns", []):
        if isinstance(column, dict) and column.get("name") == column_name:
            return engine.column_rule_severity(column, kind) == "warning"
    return False


def create_warning_acknowledgement(
    db_path, dataset_id, user_id, column_name, rule, value=None,
    note=None, scope="until_contract_change", run_id=None, now=None,
    group=None, rule_fingerprint=None, materiality_percent=None,
):
    """Acknowledge one warning group. value None acknowledges every
    value for the column and rule; a string acknowledges only that
    exact value. For grouped rules, group names one group whose
    warnings under the rule are covered (column_name is then the
    group-by column); group None covers the whole rule. Returns
    (ack_id, None) or (None, plain_error)."""
    if scope not in ACK_SCOPES:
        return None, "Pick how long the acknowledgement lasts."
    if not isinstance(column_name, str) or (
        not column_name and rule != "row_count_band"
    ):
        return None, "That warning group is not in the current contract."
    if value is not None and (
        not isinstance(value, str) or len(value) > 1000
    ):
        return None, "That warning value cannot be acknowledged."
    if group is not None and (
        not isinstance(group, str) or not group or len(group) > 1000
    ):
        return None, "That warning group cannot be acknowledged."
    if group is not None and rule not in engine.GROUP_KINDS:
        return None, (
            "Only grouped rules can be acknowledged for one "
            "group; this rule is acknowledged as a whole."
        )
    note = (note or "").strip() or None
    if note is not None and len(note) > MAX_ACK_NOTE:
        return None, f"Notes can have up to {MAX_ACK_NOTE} characters."
    materiality = None
    if materiality_percent is not None and str(
        materiality_percent
    ).strip() != "":
        materiality = _decimal_or_none(materiality_percent)
        if (
            materiality is None
            or materiality <= 0
            or materiality > MAX_ACK_MATERIALITY_PERCENT
        ):
            return None, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}."
            )
        if rule not in NUMERIC_AGGREGATE_RULES:
            return None, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    # next_delivery also gets a 30-day backstop: if no delivery
    # arrives, the acknowledgement lapses instead of applying
    # unexpectedly months later.
    expires_at = (
        (now_dt + timedelta(days=30)).isoformat()
        if scope in ("days_30", "next_delivery")
        else None
    )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, "Dataset not found."
        contract = json.loads(row["contract_json"])
        if group is not None:
            acknowledgeable = any(
                isinstance(cross, dict)
                and cross.get("kind") == rule
                and cross.get("severity") == "warning"
                and cross.get("group_by") == column_name
                for cross in contract.get("cross_rules") or []
            )
        else:
            acknowledgeable = _warning_group_is_acknowledgeable(
                contract, column_name, rule
            )
        if not acknowledgeable:
            return None, (
                "Only warnings can be acknowledged. That column and "
                "rule do not produce warnings under the current "
                "contract."
            )
        if rule in engine.CROSS_RULE_KINDS:
            # Bind to one rule instance. The dataset page passes
            # the fingerprint of the rule that fired; without one,
            # derive it when exactly one warning rule matches, and
            # refuse to guess between distinct rules.
            candidates = [
                cross for cross in contract.get("cross_rules") or []
                if isinstance(cross, dict)
                and cross.get("kind") == rule
                and cross.get("severity") == "warning"
                and (
                    cross.get("group_by") == column_name
                    if group is not None
                    else column_name
                    in _cross_rule_attributed_columns(cross)
                )
            ]
            fingerprints = {
                engine.cross_rule_fingerprint(cross)
                for cross in candidates
            }
            if rule_fingerprint is not None:
                if rule_fingerprint not in fingerprints:
                    return None, (
                        "That warning rule is not in the current "
                        "contract."
                    )
            elif len(fingerprints) == 1:
                rule_fingerprint = fingerprints.pop()
            elif len(fingerprints) > 1:
                return None, (
                    "More than one rule matches that warning; "
                    "acknowledge it from the latest run list so "
                    "the exact rule is recorded."
                )
        if rule in engine.CROSS_RULE_KINDS and value is not None:
            # A cross-field failure is a combination of columns; the
            # attributed column value alone does not identify it, so
            # cross-field acknowledgements cover the whole rule, or
            # one named group for grouped rules.
            return None, (
                "Cross-field warnings are acknowledged for the whole "
                "rule, or one group for grouped rules, not one "
                "value."
            )
        # The group must have been observed on the latest run:
        # pre-acknowledging unseen warnings would let a contract
        # pass sight unseen.
        latest = conn.execute(
            "SELECT id, violation_metadata_json FROM runs"
            " WHERE dataset_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None or (run_id is not None and latest["id"] != run_id):
            return None, (
                "A newer run has arrived since this warning list. "
                "Review the latest run before acknowledging."
            )
        if group is not None:
            observed_count = conn.execute(
                "SELECT COUNT(*) FROM violations WHERE run_id = ?"
                " AND rule = ? AND severity = 'warning'"
                " AND group_by = ? AND group_value = ?"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest["id"], rule, column_name, group,
                    rule_fingerprint, rule_fingerprint,
                ),
            ).fetchone()[0]
        else:
            observed_count = conn.execute(
                "SELECT COUNT(*) FROM violations WHERE run_id = ?"
                " AND (column_name = ?"
                "      OR (? = '' AND column_name IS NULL))"
                " AND rule = ?"
                " AND severity = 'warning'"
                " AND (? IS NULL OR value = ?)"
                " AND (? IS NULL OR rule_fingerprint = ?)",
                (
                    latest["id"], column_name, column_name, rule,
                    value, value, rule_fingerprint, rule_fingerprint,
                ),
            ).fetchone()[0]
        if not observed_count:
            return None, (
                "That warning was not on the latest run, so it "
                "cannot be acknowledged yet."
            )
        # Growth guard volume: the count on the run the owner
        # reviewed. The retained violation list is capped, so for
        # an all-values acknowledgement use the run's exact group
        # summary when it is larger; a value-specific count can
        # still understate a truncated group, which the ceiling
        # headroom and the raise control cover.
        if (
            value is None and group is None
            and latest["violation_metadata_json"]
        ):
            try:
                summary = json.loads(
                    latest["violation_metadata_json"]
                ).get("violations_summary", [])
            except ValueError:
                summary = []
            exact = sum(
                group.get("count", 0)
                for group in summary
                if group.get("rule") == rule
                and group.get("severity") == "warning"
                and (group.get("column") or "") == column_name
            )
            observed_count = max(observed_count, exact)
        ceiling = ack_ceiling_for(observed_count)
        # Deviation bound for numeric aggregate rules: the largest
        # deviation on the reviewed run, or zero when the failure
        # carried no numeric distance. The retained list is
        # capped, but aggregate rules fire once per rule or group,
        # so their deviations are never crowded out by row volume
        # in practice; a truncated list understates at worst and
        # the bound headroom plus raise control cover it.
        observed_deviation = None
        deviation_bound = None
        deviation_bounds_by_group = None
        if rule in NUMERIC_AGGREGATE_RULES:
            if group is not None:
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ? AND rule = ?"
                    " AND severity = 'warning'"
                    " AND group_by = ? AND group_value = ?"
                    " AND (? IS NULL OR rule_fingerprint = ?)"
                    " AND deviation IS NOT NULL",
                    (
                        latest["id"], rule, column_name, group,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
            else:
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ?"
                    " AND (column_name = ?"
                    "      OR (? = '' AND column_name IS NULL))"
                    " AND rule = ? AND severity = 'warning'"
                    " AND (? IS NULL OR rule_fingerprint = ?)",
                    (
                        latest["id"], column_name, column_name, rule,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
            deviations = [
                number for number in (
                    _decimal_or_none(row["deviation"])
                    for row in deviation_rows
                ) if number is not None
            ]
            observed_deviation = max(
                deviations, key=abs, default=Decimal(0)
            )
            deviation_bound = ack_deviation_bound_for(
                abs(observed_deviation)
            )
            if group is None and rule == "group_sum_equals":
                # Group failures attribute to different columns
                # (summed, subtotal, group-by), so read every
                # warning this rule fired on the reviewed run.
                deviation_rows = conn.execute(
                    "SELECT deviation, group_value FROM violations"
                    " WHERE run_id = ? AND rule = ?"
                    " AND severity = 'warning'"
                    " AND (? IS NULL OR rule_fingerprint = ?)",
                    (
                        latest["id"], rule,
                        rule_fingerprint, rule_fingerprint,
                    ),
                ).fetchall()
                deviations = [
                    number for number in (
                        _decimal_or_none(row["deviation"])
                        for row in deviation_rows
                    ) if number is not None
                ]
                observed_deviation = max(
                    deviations, key=abs, default=Decimal(0)
                )
                deviation_bound = ack_deviation_bound_for(
                    abs(observed_deviation)
                )
                # Per-group bounds: each observed group keeps its
                # own accepted deviation. A group that only
                # failed without a numeric deviation records
                # zero, like the whole-rule case. Groups never
                # observed get the floor bound only at match
                # time, so one group's fortune never funds
                # another group's.
                per_group = {}
                for dev_row in deviation_rows:
                    name = dev_row["group_value"]
                    if name is None:
                        continue
                    number = _decimal_or_none(
                        dev_row["deviation"]
                    )
                    current = per_group.get(name)
                    if current is None or (
                        number is not None
                        and abs(number) > abs(current)
                    ):
                        per_group[name] = (
                            number if number is not None
                            else Decimal(0)
                        )
                deviation_bounds_by_group = {
                    name: (
                        observed,
                        ack_deviation_bound_for(abs(observed)),
                    )
                    for name, observed in per_group.items()
                }
        existing = conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
        active = [
            ack for ack in existing
            if _ack_is_active(
                ack, row["current_contract_version_id"], now_iso
            )
        ]
        if len(active) >= MAX_ACTIVE_ACKNOWLEDGEMENTS:
            return None, (
                "This dataset already has "
                f"{MAX_ACTIVE_ACKNOWLEDGEMENTS} active warning "
                "acknowledgements. Revoke one first."
            )
        for ack in active:
            if ack["rule"] != rule:
                continue
            if (
                ack["rule_fingerprint"] is not None
                and rule_fingerprint is not None
                and ack["rule_fingerprint"] != rule_fingerprint
            ):
                continue
            ack_group = ack["group_value"]
            if group is not None or ack_group is not None:
                # A per-group acknowledgement covers that group's
                # warnings under the rule however they are
                # attributed, so it overlaps a whole-rule
                # acknowledgement for the same rule and a
                # per-group one for the same group. Different
                # groups never overlap.
                if group is not None and ack_group == group:
                    return None, (
                        "That group's warnings are already "
                        "acknowledged."
                    )
                if group is None or ack_group is None:
                    existing_scope = (
                        f"group {ack['column_name']} "
                        f"{ack_group!r} only"
                        if ack_group is not None
                        else "the whole rule"
                    )
                    return None, (
                        "An overlapping acknowledgement already "
                        f"covers part of that warning group "
                        f"({ack['column_name']} {rule}, "
                        f"{existing_scope}). Revoke it in the "
                        "acknowledgements list below first."
                    )
                continue
            if ack["column_name"] != column_name:
                continue
            if ack["value"] == value:
                return None, "That warning is already acknowledged."
            if ack["value"] is None or value is None:
                return None, (
                    "An overlapping acknowledgement already covers "
                    "part of that warning group. Revoke it first."
                )
        ack_id = conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name, rule,"
            "  value, note, scope, expires_at, created_by_user_id,"
            "  created_at, observed_count, ceiling, group_value,"
            "  rule_fingerprint, observed_deviation, deviation_bound,"
            "  deviation_bounds_by_group, materiality_percent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " ?, ?)",
            (
                dataset_id,
                row["current_contract_version_id"],
                column_name,
                rule,
                value,
                note,
                scope,
                expires_at,
                user_id,
                now_iso,
                observed_count,
                ceiling,
                group,
                rule_fingerprint,
                (
                    _decimal_text(observed_deviation)
                    if observed_deviation is not None else None
                ),
                (
                    _decimal_text(deviation_bound)
                    if deviation_bound is not None else None
                ),
                (
                    _deviation_bounds_by_group_text(
                        deviation_bounds_by_group
                    )
                    if deviation_bounds_by_group else None
                ),
                (
                    _decimal_text(materiality)
                    if materiality is not None else None
                ),
            ),
        ).lastrowid
        _audit(
            conn,
            "warning_acknowledged",
            "Warning group acknowledged",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=scope,
            value_specific=value is not None,
            group_specific=group is not None,
            has_note=note is not None,
            observed_count=observed_count,
            ceiling=ceiling,
            deviation_bounded=deviation_bound is not None,
            materiality_set=materiality is not None,
        )
        return ack_id, None


def _record_snapshot_history(
    conn, ack_id, kind, event, basis, operative_date, now_iso
):
    """Append one cadence snapshot history row. Basis may be a
    dict, JSON text, or None (a clear with no snapshot left).
    Counts and dates only: the basis snapshot itself carries
    no acknowledged values or group names, and nothing else
    is stored here."""
    parsed = _parse_cadence_basis(basis)
    # Strict allowlist: future basis fields must not leak
    # into retained history or exports without review.
    basis_dict = (
        {
            key: parsed[key]
            for key in (
                "basis", "interval_days", "window_days",
                "capped", "floored", "set_at",
            )
            if key in parsed
        }
        if parsed else None
    )
    conn.execute(
        "INSERT INTO ack_snapshot_history"
        " (acknowledgement_id, kind, event, basis_json,"
        "  window_days, operative_date, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            ack_id,
            kind,
            event,
            json.dumps(basis_dict) if basis_dict else None,
            basis_dict.get("window_days") if basis_dict else None,
            operative_date,
            now_iso,
        ),
    )
    # Bounded retention: newest rows per acknowledgement, so
    # acknowledgement churn cannot grow history without
    # limit. The dataset page states when older rows were
    # pruned via the total it cannot show.
    conn.execute(
        "DELETE FROM ack_snapshot_history"
        " WHERE acknowledgement_id = ? AND id NOT IN"
        " (SELECT id FROM ack_snapshot_history"
        "  WHERE acknowledgement_id = ?"
        "  ORDER BY id DESC LIMIT ?)",
        (ack_id, ack_id, ACK_SNAPSHOT_HISTORY_KEEP),
    )


def list_warning_acknowledgements(db_path, dataset_id, user_id, now=None):
    """Newest first, each with a plain status word, or None when the
    user does not own the dataset."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? ORDER BY id DESC LIMIT 100",
            (dataset_id,),
        ).fetchall()
    trend = {}
    if rows:
        with _connect(db_path) as conn:
            history = conn.execute(
                "SELECT acknowledgement_id, matched_count"
                " FROM ack_matched_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history:
            bucket = trend.setdefault(item["acknowledgement_id"], [])
            if len(bucket) < ACK_MATCHED_TREND_SHOW:
                bucket.append(item["matched_count"])
    snapshot_history = {}
    snapshot_history_total = {}
    if rows:
        with _connect(db_path) as conn:
            history_rows = conn.execute(
                "SELECT acknowledgement_id, kind, event,"
                " basis_json, window_days, operative_date,"
                " created_at FROM ack_snapshot_history"
                " WHERE acknowledgement_id IN (%s)"
                " ORDER BY id DESC"
                % ",".join("?" for _ in rows),
                [ack["id"] for ack in rows],
            ).fetchall()
        for item in history_rows:
            snapshot_history_total[item["acknowledgement_id"]] = (
                snapshot_history_total.get(
                    item["acknowledgement_id"], 0
                ) + 1
            )
            bucket = snapshot_history.setdefault(
                item["acknowledgement_id"], []
            )
            if len(bucket) < ACK_SNAPSHOT_HISTORY_SHOW:
                bucket.append({
                    "kind": item["kind"],
                    "event": item["event"],
                    "basis": _parse_cadence_basis(
                        item["basis_json"]
                    ),
                    "window_days": item["window_days"],
                    "operative_date": item["operative_date"],
                    "created_at": item["created_at"],
                })
    result = []
    for ack in rows:
        entry = dict(ack)
        entry["status"] = _ack_status(
            ack, row["current_contract_version_id"], now_iso
        )
        entry["active"] = entry["status"] == "active"
        entry["near_ceiling"] = bool(
            entry["active"] and ack_near_ceiling(entry)
        )
        entry["provisional"] = bool(
            entry["active"]
            and entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        entry["review_paused"] = bool(
            entry["active"]
            and ack_review_paused(entry, now_iso)
        )
        entry["legacy"] = ack_is_legacy(entry)
        entry["provisional_basis"] = _parse_cadence_basis(
            entry.get("provisional_basis")
        )
        entry["review_basis"] = _parse_cadence_basis(
            entry.get("review_basis")
        )
        # Last deliveries matched volume, oldest first, as plain
        # numbers. Acknowledgements from before the history fall
        # back to their latest matched count alone.
        matched_trend = list(reversed(trend.get(entry["id"], [])))
        if not matched_trend and entry.get("last_matched_count") is not None:
            matched_trend = [entry["last_matched_count"]]
        entry["matched_trend"] = matched_trend
        entry["snapshot_history"] = snapshot_history.get(
            entry["id"], []
        )
        entry["snapshot_history_total"] = (
            snapshot_history_total.get(entry["id"], 0)
        )
        result.append(entry)
    return result


def revoke_warning_acknowledgement(db_path, ack_id, dataset_id, user_id):
    """Owner only. Returns True when an active acknowledgement was
    revoked; the warning counts again from the next run."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET revoked_at = ?"
            " WHERE id = ? AND dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL",
            (_utc_now(), ack_id, dataset_id),
        )
        if cur.rowcount == 0:
            return False
        _audit(
            conn,
            "warning_acknowledgement_revoked",
            "Warning acknowledgement revoked",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
        )
        return True


def active_warning_acknowledgements(
    db_path, dataset_id, contract_version_id, now=None,
    source=None,
):
    """Acknowledgements in force for a run pinned to this contract
    version: not revoked, not consumed, not expired, and made under
    the same contract version (a contract change reactivates).

    A legacy acknowledgement past its forced-review deadline
    pauses: scheduled re-checks no longer apply it, so those
    warnings resurface. A real delivery (manual, API, or URL
    fetch) still applies it under the old unlimited terms and
    backfills the standard guards, which is one of the two
    ways out of the pause; setting explicit limits is the
    other. Provisional backfilled guards are flagged on the
    entry so excess wording can say the limits are
    provisional."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
    result = []
    for row in rows:
        if not _ack_is_active(row, contract_version_id, now_iso):
            continue
        entry = dict(row)
        entry["provisional"] = bool(
            entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        if ack_review_paused(entry, now_iso) and source not in (
            "manual", "api", "url",
        ):
            continue
        result.append(entry)
    return result


def warning_acknowledgement_matcher(
    acknowledgements, aggregate_cap=None,
    aggregate_deviation_cap=None, slot_queue_times=None,
):
    """Engine matcher (column, rule, value, group, group_by) ->
    bool. A value-specific acknowledgement matches only that exact
    value; a value-free one matches every value for the column and
    rule. A per-group acknowledgement matches that named group's
    warnings under the grouped rule however they are attributed,
    and no other group's.

    Growth guard: each acknowledgement covers up to its ceiling of
    matching warnings in one delivery, in the order validation
    reports them. Matches past the ceiling return False, so they
    count as ordinary unacknowledged warnings for that run, and
    are tallied on matcher.excess for disclosure. A NULL ceiling
    (acknowledgements made before the guard) is unlimited. One
    matcher serves one validation; counts never carry across runs.

    Two more guards share the excess tally, each tallied apart so
    disclosure can name the guard that fired. Deviation bound: a
    numeric aggregate acknowledgement covers only deviations up
    to its bound; a larger deviation, or a failure with no
    numeric deviation under a bounded acknowledgement, counts
    again. Aggregate cap: total acknowledged warnings in the
    delivery stop at the dataset cap, so many per-group
    ceilings cannot multiply into unbounded cover. Streaming
    credits in validation order, then finalize() reassigns cap
    credit fairly: each acknowledgement's reviewed volume is
    reserved first and shared headroom is split in proportion
    to growth past reviewed volume, so excess is attributed to
    the acknowledgements that grew, independent of row or rule
    order. Each excess warning carries exactly one reason:
    ceiling, then deviation, then aggregate cap, then the
    aggregate deviation cap, in that precedence.
    Per-acknowledgement reasons land on
    ack_info[id]["excess_reasons"]. The aggregate deviation
    cap bounds total acknowledged absolute deviation across
    numeric aggregate acknowledgements; finalize() demotes
    the largest credited deviations first, so attribution does
    not depend on validation order. Excess from an
    acknowledgement whose backfilled guards are still
    provisional is tallied apart, so alert and run wording can
    say the limits are provisional.

    A whole-rule group-sum acknowledgement with per-group
    bounds judges each group against its own bound; a group
    never observed when the acknowledgement was made gets the
    floor bound only. An owner-set materiality percentage of
    the expected total widens the bound when it is larger.
    Legacy acknowledgements (no ceiling, or a numeric rule
    with no deviation bound) match unlimited on this delivery
    and record what they matched on ack_info, so the caller
    can backfill the standard guards for the next delivery.
    """
    groups = {}
    group_entries = {}
    ack_info = {}
    for ack in acknowledgements:
        # Whole-file acknowledgements store an empty column; their
        # violations carry no column at all.
        column = ack["column_name"] or None
        entry = {
            "id": ack["id"],
            "column": column,
            "rule": ack["rule"],
            "value": ack["value"],
            "group": ack.get("group_value"),
            "group_by": (
                ack["column_name"]
                if ack.get("group_value") is not None else None
            ),
            "rule_fingerprint": ack.get("rule_fingerprint"),
            "ceiling": ack.get("ceiling"),
            "observed_count": ack.get("observed_count"),
            "deviation_bound": ack.get("deviation_bound"),
            "observed_deviation": ack.get("observed_deviation"),
            "deviation_bounds_by_group": (
                _parse_deviation_bounds_by_group(
                    ack.get("deviation_bounds_by_group")
                )
            ),
            "materiality_percent": ack.get(
                "materiality_percent"
            ),
            "legacy": (
                ack.get("ceiling") is None
                or ack.get("observed_count") is None
                or (
                    ack["rule"] in NUMERIC_AGGREGATE_RULES
                    and ack.get("deviation_bound") is None
                )
            ),
            "backfill_deviations": {},
            "provisional": bool(ack.get("provisional")),
            "refill_credited_at": ack.get("last_refill_at") or "",
            "ack_created_at": ack.get("created_at") or "",
            "matched": 0,
            "excess_reasons": {},
            # Every guard that demonstrably fired on an excess
            # warning; excess_reasons keeps the single
            # precedence winner for the counters, guard_reasons
            # discloses the rest so simultaneous violations
            # are not hidden behind the winner.
            "guard_reasons": {},
        }
        if entry["group"] is not None:
            group_entries.setdefault(
                (entry["group_by"], ack["rule"], entry["group"]), []
            ).append(entry)
        else:
            groups.setdefault((column, ack["rule"]), []).append(entry)
        ack_info[ack["id"]] = entry

    credited_keys = {}
    aggregate_excess_keys = {}
    # Absolute deviation per candidate key, for the aggregate
    # deviation cap finalize pass.
    deviation_by_key = {}

    def _excess(entry, reason, key=None, also=()):
        matches.excess += 1
        matches.excess_by_ack[entry["id"]] = (
            matches.excess_by_ack.get(entry["id"], 0) + 1
        )
        reasons = entry["excess_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
        guards = entry["guard_reasons"]
        for fired in (reason, *also):
            guards[fired] = guards.get(fired, 0) + 1
        if entry.get("provisional"):
            matches.provisional_excess += 1
        if reason == "aggregate_cap":
            matches.aggregate_excess += 1
            if key is not None:
                aggregate_excess_keys.setdefault(
                    entry["id"], []
                ).append(key)
        elif reason == "deviation":
            matches.deviation_excess += 1
        elif reason == "aggregate_deviation_cap":
            matches.aggregate_deviation_excess += 1
        return False

    def matches(
        column, rule, value, group=None, group_by=None,
        rule_fingerprint=None, deviation=None, row=None,
        expected=None,
    ):
        candidates = list(groups.get((column, rule), ()))
        if group is not None:
            candidates += group_entries.get((group_by, rule, group), ())
        for entry in candidates:
            if (
                entry["rule_fingerprint"] is not None
                and entry["rule_fingerprint"] != rule_fingerprint
            ):
                continue
            if entry["value"] is not None and entry["value"] != value:
                continue
            entry["matched"] += 1
            if entry["legacy"]:
                delivered_now = _decimal_or_none(deviation)
                key_group = group
                current = entry["backfill_deviations"].get(
                    key_group
                )
                if current is None or (
                    delivered_now is not None
                    and (
                        current is None
                        or abs(delivered_now) > abs(current)
                    )
                ):
                    entry["backfill_deviations"][key_group] = (
                        delivered_now
                        if delivered_now is not None
                        else Decimal(0)
                    )
            ceiling = entry["ceiling"]
            ceiling_fired = (
                ceiling is not None
                and entry["matched"] > ceiling
            )
            deviation_fired = False
            bound = _decimal_or_none(entry["deviation_bound"])
            observed = _decimal_or_none(
                entry["observed_deviation"]
            )
            per_group = entry["deviation_bounds_by_group"]
            if per_group and group is not None:
                if group in per_group:
                    observed, bound = per_group[group]
                else:
                    # Never observed when acknowledged: the
                    # floor bound only, either direction.
                    observed, bound = Decimal(0), ACK_DEVIATION_FLOOR
            materiality = _decimal_or_none(
                entry["materiality_percent"]
            )
            expected_total = _decimal_or_none(expected)
            if (
                bound is not None
                and materiality is not None
                and expected_total is not None
            ):
                with localcontext() as context:
                    context.prec = 60
                    material = (
                        abs(expected_total) * materiality / 100
                    )
                bound = max(bound, material)
            if bound is not None:
                delivered = _decimal_or_none(deviation)
                sign_flip = (
                    delivered is not None
                    and observed not in (None, Decimal(0))
                    and delivered != 0
                    and (delivered < 0) != (observed < 0)
                )
                # A non-numeric failure (missing group, blank
                # total) under an acknowledgement that reviewed
                # no amount is the same failure mode the owner
                # accepted; under one that reviewed an amount it
                # is a mode change and counts again.
                same_non_numeric = (
                    delivered is None
                    and observed == Decimal(0)
                )
                if not same_non_numeric and (
                    delivered is None
                    or abs(delivered) > bound
                    or sign_flip
                ):
                    deviation_fired = True
            aggregate_full = (
                aggregate_cap is not None
                and matches.acknowledged_total >= aggregate_cap
            )
            if ceiling_fired or deviation_fired:
                also = []
                if ceiling_fired and deviation_fired:
                    also.append("deviation")
                if aggregate_full:
                    also.append("aggregate_cap")
                return _excess(
                    entry,
                    "ceiling" if ceiling_fired else "deviation",
                    also=also,
                )
            key = (column, rule, group, group_by, row)
            delivered_abs = _decimal_or_none(deviation)
            if delivered_abs is not None:
                deviation_by_key.setdefault(key, []).append(
                    (entry["id"], abs(delivered_abs))
                )
            if aggregate_full:
                return _excess(entry, "aggregate_cap", key)
            matches.acknowledged_total += 1
            if (
                aggregate_cap is not None
                or aggregate_deviation_cap is not None
            ):
                credited_keys.setdefault(entry["id"], []).append(
                    key
                )
            return True
        return False

    def finalize():
        """Reassign aggregate-cap credit fairly, then enforce
        the aggregate deviation cap; return (demoted_keys,
        promoted_keys) for the engine counts. Idempotent: a
        second call moves nothing."""
        if matches._finalized:
            return [], []
        if aggregate_cap is None and (
            aggregate_deviation_cap is None
        ):
            return [], []
        matches._finalized = True
        demoted = []
        promoted = []
        promoted_counts = {}

        def tally(ack_id, reason, delta):
            entry = ack_info[ack_id]
            reasons = entry["excess_reasons"]
            reasons[reason] = reasons.get(reason, 0) + delta
            if not reasons[reason]:
                del reasons[reason]
            guards = entry["guard_reasons"]
            guards[reason] = guards.get(reason, 0) + delta
            if not guards[reason]:
                del guards[reason]
            matches.excess += delta
            if reason == "aggregate_cap":
                matches.aggregate_excess += delta
            elif reason == "aggregate_deviation_cap":
                matches.aggregate_deviation_excess += delta
            if entry.get("provisional"):
                matches.provisional_excess += delta
            matches.excess_by_ack[ack_id] = (
                matches.excess_by_ack.get(ack_id, 0) + delta
            )
            if not matches.excess_by_ack[ack_id]:
                del matches.excess_by_ack[ack_id]

        if aggregate_cap is not None:
            candidates = {}
            for ack_id in ack_info:
                credited = len(credited_keys.get(ack_id, ()))
                excess = len(
                    aggregate_excess_keys.get(ack_id, ())
                )
                if credited or excess:
                    candidates[ack_id] = credited + excess
            if sum(candidates.values()) > aggregate_cap:
                reserves = {}
                for ack_id, total in candidates.items():
                    observed = ack_info[ack_id]["observed_count"]
                    reserves[ack_id] = (
                        total if observed is None
                        else min(total, observed)
                    )

                def split(amount, weights):
                    total_weight = sum(weights.values())
                    if amount <= 0 or total_weight <= 0:
                        return {ack_id: 0 for ack_id in weights}
                    shares = {}
                    remainders = []
                    for ack_id, weight in weights.items():
                        exact = amount * weight
                        shares[ack_id] = exact // total_weight
                        remainders.append(
                            (exact % total_weight, ack_id)
                        )
                    leftover = amount - sum(shares.values())
                    for _remainder, ack_id in sorted(
                        remainders, reverse=True
                    )[:leftover]:
                        shares[ack_id] += 1
                    return shares

                if sum(reserves.values()) <= aggregate_cap:
                    growth = {
                        ack_id: (
                            candidates[ack_id]
                            - reserves[ack_id]
                        )
                        for ack_id in candidates
                    }
                    extra = split(
                        aggregate_cap
                        - sum(reserves.values()),
                        growth,
                    )
                    quotas = {
                        ack_id: (
                            reserves[ack_id] + extra[ack_id]
                        )
                        for ack_id in candidates
                    }
                else:
                    quotas = split(aggregate_cap, reserves)
                for ack_id, quota in quotas.items():
                    credited = credited_keys.get(ack_id, [])
                    excess_keys = aggregate_excess_keys.get(
                        ack_id, []
                    )
                    if len(credited) > quota:
                        move = credited[quota:]
                        demoted.extend(move)
                        tally(
                            ack_id, "aggregate_cap", len(move)
                        )
                    elif quota > len(credited):
                        move = excess_keys[
                            : quota - len(credited)
                        ]
                        promoted.extend(move)
                        promoted_counts[ack_id] = len(move)
                        tally(
                            ack_id, "aggregate_cap", -len(move)
                        )

        if aggregate_deviation_cap is not None:
            # Credited numeric warnings after the count-cap
            # pass, with the deviation each carries. Demote
            # the largest absolute deviations first until the
            # total fits, so the biggest accepted deviation
            # resurfaces before smaller ones and attribution
            # never depends on validation order.
            demoted_counts = {}
            for key in demoted:
                demoted_counts[key] = (
                    demoted_counts.get(key, 0) + 1
                )
            remaining_deviations = {
                key: list(entries)
                for key, entries in deviation_by_key.items()
            }

            def take_deviation(key, ack_id=None):
                entries = remaining_deviations.get(key, [])
                for index, (owner, amount) in enumerate(
                    entries
                ):
                    if ack_id is None or owner == ack_id:
                        del entries[index]
                        return owner, amount
                return None

            credited_deviations = []
            for ack_id, keys in credited_keys.items():
                for key in keys:
                    if demoted_counts.get(key):
                        demoted_counts[key] -= 1
                        take_deviation(key, ack_id)
                        continue
                    taken = take_deviation(key, ack_id)
                    if taken is not None:
                        credited_deviations.append(
                            (key, ack_id, taken[1])
                        )
            for key in promoted:
                taken = take_deviation(key)
                if taken is not None:
                    credited_deviations.append(
                        (key, taken[0], taken[1])
                    )
            total = sum(
                (amount for _k, _a, amount
                 in credited_deviations),
                Decimal(0),
            )
            if total > aggregate_deviation_cap:
                credited_deviations.sort(
                    key=lambda item: (
                        -item[2], str(item[0]), item[1]
                    )
                )
                for key, ack_id, amount in credited_deviations:
                    if total <= aggregate_deviation_cap:
                        break
                    total -= amount
                    if key in promoted:
                        # Promoted by the count cap, demoted
                        # by deviation: net no engine move,
                        # one excess warning under the
                        # deviation reason. The aggregate cap
                        # also fired on it while streaming, so
                        # disclose both guards.
                        promoted.remove(key)
                        guards = ack_info[ack_id][
                            "guard_reasons"
                        ]
                        guards["aggregate_cap"] = (
                            guards.get("aggregate_cap", 0) + 1
                        )
                    else:
                        demoted.append(key)
                    tally(
                        ack_id,
                        "aggregate_deviation_cap",
                        1,
                    )
            # Refill: deviation demotion frees count-cap
            # headroom, so the next aggregate-excess warnings
            # take the freed credit instead of the cap going
            # unused. Priority rotates to the least recently
            # refill-credited rule identity: acknowledgements
            # sharing a column and rule kind share one queue
            # slot, so splitting one acknowledgement into
            # several cannot multiply its turns. A slot's
            # queue time is the latest credit-or-creation time
            # among its members, so a fresh split joins the
            # back of the queue instead of jumping ahead, and
            # crediting any member credits the slot (the
            # stamp lands on every member). Acknowledgement
            # id breaks ties, then validation order within
            # one acknowledgement. A candidate whose
            # deviation would break the deviation cap is
            # skipped and that guard is disclosed for it.
            if aggregate_cap is not None:
                credited_final = (
                    matches.acknowledged_total
                    - len(demoted) + len(promoted)
                )
                headroom = aggregate_cap - credited_final
                if headroom > 0:
                    # Sleeper floor: a never-credited
                    # acknowledgement queues by creation time,
                    # but not ahead of the current credit
                    # cycle, so an old sleeper cannot jump
                    # past everyone credited since it was made.
                    credited_stamps = [
                        info["refill_credited_at"]
                        for info in ack_info.values()
                        if info.get("refill_credited_at")
                    ]
                    sleeper_floor = (
                        min(credited_stamps)
                        if credited_stamps else ""
                    )
                    slot_times = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        stamp = (
                            info.get("refill_credited_at")
                            or max(
                                info.get("ack_created_at") or "",
                                sleeper_floor,
                            )
                        )
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp
                    # Persisted slot clock: monotonic across
                    # member removal and reactivation.
                    for slot, stamp in (
                        slot_queue_times or {}
                    ).items():
                        if stamp > slot_times.get(slot, ""):
                            slot_times[slot] = stamp

                    slot_credited = {}
                    for info in ack_info.values():
                        slot = (info["column"], info["rule"])
                        if info.get("refill_credited_at"):
                            slot_credited[slot] = True
                    for slot in (slot_queue_times or {}):
                        slot_credited[slot] = True

                    def refill_priority(ack_id):
                        info = ack_info[ack_id]
                        slot = (info["column"], info["rule"])
                        return (
                            slot_times.get(slot, ""),
                            # At equal queue time a slot that
                            # has never taken credit goes
                            # before one credited at that
                            # moment: the sleeper floor caps
                            # aging at the cycle start, it
                            # does not erase the wait.
                            1 if slot_credited.get(slot) else 0,
                            ack_id,
                        )

                    for ack_id in sorted(
                        aggregate_excess_keys,
                        key=refill_priority,
                    ):
                        if headroom <= 0:
                            break
                        excess_keys = aggregate_excess_keys[
                            ack_id
                        ]
                        start = promoted_counts.get(ack_id, 0)
                        for key in excess_keys[start:]:
                            if headroom <= 0:
                                break
                            amount = Decimal(0)
                            for owner, value in (
                                remaining_deviations.get(
                                    key, []
                                )
                            ):
                                if owner == ack_id:
                                    amount = value
                                    break
                            if (
                                total + amount
                                > aggregate_deviation_cap
                            ):
                                guards = ack_info[ack_id][
                                    "guard_reasons"
                                ]
                                guards[
                                    "aggregate_deviation_cap"
                                ] = guards.get(
                                    "aggregate_deviation_cap",
                                    0,
                                ) + 1
                                continue
                            total += amount
                            promoted.append(key)
                            if ack_id not in (
                                matches.refill_credited
                            ):
                                matches.refill_credited.append(
                                    ack_id
                                )
                            tally(
                                ack_id, "aggregate_cap", -1
                            )
                            headroom -= 1
        return demoted, promoted

    matches.finalize = finalize
    matches.refill_credited = []
    matches._finalized = False
    matches.excess = 0
    matches.excess_by_ack = {}
    matches.aggregate_excess = 0
    matches.deviation_excess = 0
    matches.aggregate_deviation_excess = 0
    matches.provisional_excess = 0
    matches.aggregate_cap = aggregate_cap
    matches.aggregate_deviation_cap = (
        _decimal_text(aggregate_deviation_cap)
        if aggregate_deviation_cap is not None else None
    )
    matches.acknowledged_total = 0
    matches.ack_info = ack_info
    return matches


def raise_acknowledgement_ceiling(
    db_path, ack_id, dataset_id, user_id, ceiling, now=None
):
    """Raise one active acknowledgement's growth ceiling, or set
    one explicitly on a legacy acknowledgement before its
    backfill delivery. Owner only. Returns (True, None) or
    (False, plain_error). Audit-logged with counts only."""
    if (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        current = ack["ceiling"]
        if current is not None and ceiling <= current:
            return False, (
                f"The ceiling is already {current:,}. Enter a "
                "larger number to raise it."
            )
        fully_bounded = (
            ack["rule"] not in NUMERIC_AGGREGATE_RULES
            or ack["deviation_bound"] is not None
        )
        conn.execute(
            "UPDATE warning_acknowledgements SET ceiling = ?,"
            " backfill_declined_at = NULL,"
            " review_deadline_at = CASE WHEN ?"
            "   THEN NULL ELSE review_deadline_at END,"
            " review_warned_at = CASE WHEN ?"
            "   THEN NULL ELSE review_warned_at END,"
            " review_paused_alerted_at = CASE WHEN ?"
            "   THEN NULL ELSE review_paused_alerted_at END,"
            " review_snoozed_at = CASE WHEN ?"
            "   THEN NULL ELSE review_snoozed_at END,"
            " review_snooze_reason = CASE WHEN ?"
            "   THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                ceiling,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_ceiling_raised",
            "Warning acknowledgement ceiling raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=current,
            ceiling=ceiling,
        )
        return True, None


def raise_acknowledgement_deviation_bound(
    db_path, ack_id, dataset_id, user_id, bound, now=None
):
    """Raise one active acknowledgement's deviation bound. Owner
    only. Returns (True, None) or (False, plain_error). The raise
    is audit-logged with the bounds the owner set."""
    parsed = _decimal_or_none(bound)
    if (
        parsed is None
        or parsed <= 0
        or parsed > MAX_ACK_DEVIATION_BOUND
    ):
        return False, (
            "The deviation bound must be a number above 0 and at "
            f"most {_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
        )
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        current = _decimal_or_none(ack["deviation_bound"])
        if current is None and ack["rule"] not in (
            NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound to "
                "raise."
            )
        if current is not None and parsed <= current:
            return False, (
                f"The deviation bound is already "
                f"{_decimal_text(current)}. Enter a larger number "
                "to raise it."
            )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        if per_group:
            per_group = {
                name: (observed, max(bound, parsed))
                for name, (observed, bound) in per_group.items()
            }
        fully_bounded = ack["ceiling"] is not None
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET deviation_bound = ?,"
            "     deviation_bounds_by_group = ?,"
            "     backfill_declined_at = NULL,"
            "     review_deadline_at = CASE WHEN ?"
            "       THEN NULL ELSE review_deadline_at END,"
            "     review_warned_at = CASE WHEN ?"
            "       THEN NULL ELSE review_warned_at END,"
            "     review_paused_alerted_at = CASE WHEN ?"
            "       THEN NULL ELSE review_paused_alerted_at END,"
            "     review_snoozed_at = CASE WHEN ?"
            "       THEN NULL ELSE review_snoozed_at END,"
            "     review_snooze_reason = CASE WHEN ?"
            "       THEN NULL ELSE review_snooze_reason END"
            " WHERE id = ?",
            (
                _decimal_text(parsed),
                (
                    _deviation_bounds_by_group_text(per_group)
                    if per_group
                    else ack["deviation_bounds_by_group"]
                ),
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                1 if fully_bounded else 0,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_deviation_bound_raised",
            "Warning acknowledgement deviation bound raised",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_deviation_bound=(
                _decimal_text(current)
                if current is not None else None
            ),
            deviation_bound=_decimal_text(parsed),
        )
        return True, None


def set_ack_aggregate_cap(db_path, dataset_id, user_id, cap):
    """Set or clear (cap None) the dataset cap on total
    acknowledged warnings per delivery. Owner only, audit-logged
    with counts. Clearing returns to the derived default.
    Returns (True, None) or (False, plain_error)."""
    if cap is not None and (
        not isinstance(cap, int)
        or isinstance(cap, bool)
        or cap < 1
        or cap > MAX_ACK_AGGREGATE_CAP
    ):
        return False, (
            "The dataset acknowledgement cap must be a whole "
            f"number between 1 and {MAX_ACK_AGGREGATE_CAP:,}, or "
            "blank for the derived default."
        )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_cap"]
        conn.execute(
            "UPDATE datasets SET ack_aggregate_cap = ? WHERE id = ?",
            (cap, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_cap_set",
            "Dataset acknowledgement aggregate cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_cap=previous,
            aggregate_cap=cap,
        )
        return True, None


def claim_next_delivery_acknowledgements(db_path, ack_ids):
    """Atomically claim next-delivery acknowledgements for the
    delivery being validated. Returns the ids this delivery won;
    a concurrent delivery that loses the claim does not get the
    benefit. The run id is attached after the run is saved."""
    claimed = []
    if not ack_ids:
        return claimed
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            cur = conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_at = ?"
                " WHERE id = ? AND consumed_at IS NULL"
                " AND revoked_at IS NULL"
                " AND scope = 'next_delivery'",
                (_utc_now(), ack_id),
            )
            if cur.rowcount:
                claimed.append(ack_id)
    return claimed


def consume_next_delivery_acknowledgements(db_path, ack_ids, run_id):
    """Attach the claiming delivery's run id to claimed
    next-delivery acknowledgements and audit the consumption
    (metadata only: acknowledgement and run ids)."""
    if not ack_ids:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id in ack_ids:
            ack = conn.execute(
                "SELECT a.dataset_id, d.user_id, d.workspace_id"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ? AND a.consumed_run_id IS NULL"
                " AND a.scope = 'next_delivery'",
                (ack_id,),
            ).fetchone()
            if ack is None:
                continue
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET consumed_run_id = ? WHERE id = ?",
                (run_id, ack_id),
            )
            _audit(
                conn,
                "warning_acknowledgement_consumed",
                "Next-delivery warning acknowledgement consumed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
            )


def renew_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Extend an active 30-day acknowledgement by 30 more days
    from now, so an expiry alert is actionable before the warning
    floods back. Clears the expiry alert markers so the new
    expiry warns again. Owner only, audit-logged. Returns
    (True, None) or (False, plain_error)."""
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        if ack["scope"] != "days_30":
            return False, (
                "Only 30-day acknowledgements can be renewed. "
                "Revoke and acknowledge again to change the scope."
            )
        expires_at = (now_dt + timedelta(days=30)).isoformat()
        conn.execute(
            "UPDATE warning_acknowledgements SET expires_at = ?,"
            " expiry_alerted_at = NULL, expired_alerted_at = NULL"
            " WHERE id = ?",
            (expires_at, ack_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_renewed",
            "Warning acknowledgement renewed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            scope=ack["scope"],
        )
        return True, None


_ACK_ALERT_MARKERS = {
    "expiring": "expiry_alerted_at",
    "expired": "expired_alerted_at",
    "reactivated": "reactivated_alerted_at",
}


def acknowledgement_alert_candidates(db_path):
    """Acknowledgements that may need an expiry or reactivation
    alert: not revoked, not consumed, with the dataset facts the
    scheduler needs to judge and route the alert. Sample datasets
    are excluded; their warnings are onboarding help."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name, d.user_id,"
            " d.workspace_id, d.contract_json,"
            " d.current_contract_version_id,"
            " v.created_at AS current_version_created_at,"
            " sc.enabled AS schedule_enabled,"
            " ds.source_url AS source_url,"
            " d.archived_at AS archived_at"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " LEFT JOIN contract_versions v"
            "   ON v.id = d.current_contract_version_id"
            " LEFT JOIN schedules sc ON sc.dataset_id = d.id"
            " LEFT JOIN dataset_settings ds"
            "   ON ds.dataset_id = d.id"
            " WHERE a.revoked_at IS NULL AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id"
        ).fetchall()
    return [
        dict(row)
        for row in rows
        if not _is_sample_contract_json(row["contract_json"])
    ]


def mark_acknowledgement_alerted(db_path, ack, kind, now=None):
    """Record that one lifecycle alert fired for an acknowledgement,
    exactly once per kind. Returns True when this call marked it.
    Expiry and reactivation are audit-logged (metadata only);
    the expiring-soon warning is an alert, not a state change,
    so it is not audited."""
    column = _ACK_ALERT_MARKERS[kind]
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind in ("expired", "reactivated"):
            _audit(
                conn,
                f"warning_acknowledgement_{kind}",
                "Warning acknowledgement "
                + (
                    "expired"
                    if kind == "expired"
                    else "reactivated by a contract change"
                ),
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def ack_refill_slot_times(db_path, dataset_id):
    """Persisted refill queue time per rule identity, keyed the
    way the matcher keys slots: (column or None, rule)."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT column_name, rule, queue_time"
            " FROM ack_refill_slots WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchall()
    return {
        (row["column_name"] or None, row["rule"]): row["queue_time"]
        for row in rows
    }


def ack_refill_queue(ack_list, slot_queue_times=None):
    """Refill queue order for the dataset page, computed exactly
    as the matcher computes it: acknowledgements sharing a column
    and rule kind share one slot, a slot queues by the latest
    credit-or-creation time among its active members (never ahead
    of the current credit cycle for sleepers, never behind the
    persisted slot clock), never-credited slots go before credited
    ones at equal time, and the oldest member id breaks ties.
    Returns ordered slots with 1-based positions and member ids,
    so the page can show both the order and the grouping."""
    active = [a for a in ack_list if a.get("active")]
    credited_stamps = [
        a["last_refill_at"] for a in active
        if a.get("last_refill_at")
    ]
    sleeper_floor = min(credited_stamps) if credited_stamps else ""
    slots = {}
    for ack in active:
        slot = (ack["column_name"] or None, ack["rule"])
        stamp = ack.get("last_refill_at") or max(
            ack.get("created_at") or "", sleeper_floor)
        entry = slots.setdefault(slot, {
            "column_name": slot[0],
            "rule": slot[1],
            "queue_time": "",
            "credited": False,
            "member_ids": [],
        })
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        if ack.get("last_refill_at"):
            entry["credited"] = True
        entry["member_ids"].append(ack["id"])
    for slot, stamp in (slot_queue_times or {}).items():
        entry = slots.get(slot)
        if entry is None:
            continue
        if stamp > entry["queue_time"]:
            entry["queue_time"] = stamp
        entry["credited"] = True
    ordered = sorted(
        slots.values(),
        key=lambda e: (
            e["queue_time"],
            1 if e["credited"] else 0,
            min(e["member_ids"]),
        ),
    )
    for position, entry in enumerate(ordered, start=1):
        entry["position"] = position
        entry["member_ids"].sort()
    return ordered


def expire_orphan_refill_slots(db_path, now=None):
    """Delete persisted refill slots whose rule identity has no
    acknowledgement rows left and that have not updated in
    REFILL_SLOT_ORPHAN_DAYS days. A slot with any member rows,
    even revoked ones, is kept: reactivation rejoins at the slot
    stamp. Each expiry is audited to the dataset owner. Returns
    the expired slots."""
    now_dt = now or datetime.now(timezone.utc)
    cutoff = (
        now_dt - timedelta(days=REFILL_SLOT_ORPHAN_DAYS)
    ).isoformat()
    expired = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT s.dataset_id, s.column_name, s.rule,"
            " s.queue_time, s.updated_at, d.user_id,"
            " d.workspace_id"
            " FROM ack_refill_slots s"
            " JOIN datasets d ON d.id = s.dataset_id"
            " WHERE s.updated_at < ?"
            " AND NOT EXISTS ("
            "  SELECT 1 FROM warning_acknowledgements a"
            "  WHERE a.dataset_id = s.dataset_id"
            "  AND a.column_name = s.column_name"
            "  AND a.rule = s.rule)"
            " ORDER BY s.dataset_id, s.column_name, s.rule",
            (cutoff,),
        ).fetchall()
        for row in rows:
            conn.execute(
                "DELETE FROM ack_refill_slots"
                " WHERE dataset_id = ? AND column_name = ?"
                " AND rule = ?",
                (row["dataset_id"], row["column_name"],
                 row["rule"]),
            )
            _audit(
                conn,
                "acknowledgement_refill_slot_expired",
                "Unused refill queue place expired; "
                "no records were deleted",
                row["user_id"],
                row["workspace_id"],
                row["dataset_id"],
            )
            expired.append({
                "dataset_id": row["dataset_id"],
                "column_name": row["column_name"] or None,
                "rule": row["rule"],
                "queue_time": row["queue_time"],
                "updated_at": row["updated_at"],
            })
    return expired


def guard_notice_pending(db_path, user_id):
    """True while the one-time guard/digest numbers notice is
    still owed to this existing owner."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT guard_notice_pending FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return bool(row and row["guard_notice_pending"])


def dismiss_guard_notice(db_path, user_id):
    """Dismiss the one-time notice; audited, idempotent."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE users SET guard_notice_pending = 0,"
            " guard_notice_dismissed_at = ?"
            " WHERE id = ? AND guard_notice_pending = 1",
            (_utc_now(), user_id),
        )
        if cursor.rowcount:
            _audit(
                conn,
                "guard_numbers_notice_dismissed",
                "Guard numbers notice dismissed",
                user_id,
            )
        return bool(cursor.rowcount)


def record_ack_matched_counts(
    db_path, matcher, run_id, delivery=True
):
    """Persist each acknowledgement's matched volume on the run
    just saved, for the near-ceiling indicator. Matched includes
    warnings past the ceiling: that volume is exactly what the
    indicator must not hide. On a real delivery, acknowledgements
    that received refill credit are stamped with this run, so
    refill priority rotates to the least recently credited on
    the next delivery; scheduled re-checks never move the
    rotation."""
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            conn.execute(
                "UPDATE warning_acknowledgements"
                " SET last_matched_count = ?,"
                "     last_matched_run_id = ?"
                " WHERE id = ?",
                (info.get("matched", 0), run_id, ack_id),
            )
            # Trend history: one row per delivery the
            # acknowledgement was in force for, pruned to the
            # newest rows so the table stays bounded.
            conn.execute(
                "INSERT INTO ack_matched_history"
                " (acknowledgement_id, run_id, matched_count,"
                "  created_at) VALUES (?, ?, ?, ?)",
                (ack_id, run_id, info.get("matched", 0), _utc_now()),
            )
            conn.execute(
                "DELETE FROM ack_matched_history"
                " WHERE acknowledgement_id = ? AND id NOT IN"
                " (SELECT id FROM ack_matched_history"
                "  WHERE acknowledgement_id = ?"
                "  ORDER BY id DESC LIMIT ?)",
                (ack_id, ack_id, ACK_MATCHED_HISTORY_KEEP),
            )
        if delivery:
            credited_ids = [
                ack_id
                for ack_id in getattr(
                    matcher, "refill_credited", []
                )
                if ack_id in ack_info
            ]
            credited_slots = set()
            for ack_id in credited_ids:
                row = conn.execute(
                    "SELECT dataset_id, column_name, rule"
                    " FROM warning_acknowledgements"
                    " WHERE id = ?",
                    (ack_id,),
                ).fetchone()
                if row is not None:
                    credited_slots.add((
                        row["dataset_id"],
                        row["column_name"],
                        row["rule"],
                    ))
            # Credit lands on the whole rule-identity slot,
            # not only the member that took the refill, so
            # the slot rotates as one queue position. Every
            # member in the dataset is stamped, active or
            # not, so a reactivated member rejoins at the
            # slot stamp instead of its old one, and the
            # persisted slot clock only moves forward.
            now_iso = _utc_now()
            for dataset_id, stored_column, rule in credited_slots:
                conn.execute(
                    "UPDATE warning_acknowledgements"
                    " SET last_refill_at = ?"
                    " WHERE dataset_id = ?"
                    " AND column_name = ? AND rule = ?"
                    " AND (last_refill_at IS NULL"
                    "      OR last_refill_at < ?)",
                    (
                        now_iso, dataset_id, stored_column,
                        rule, now_iso,
                    ),
                )
                conn.execute(
                    "INSERT INTO ack_refill_slots"
                    " (dataset_id, column_name, rule,"
                    "  queue_time, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (dataset_id, column_name, rule)"
                    " DO UPDATE SET"
                    " queue_time = max(queue_time,"
                    "                  excluded.queue_time),"
                    " updated_at = max(updated_at,"
                    "                  excluded.updated_at)",
                    (
                        dataset_id, stored_column, rule,
                        now_iso, now_iso,
                    ),
                )


def set_acknowledgement_materiality(
    db_path, ack_id, dataset_id, user_id, percent, now=None
):
    """Set or clear (percent None or blank) one active numeric
    aggregate acknowledgement's materiality percentage. Owner
    only, audit-logged with the percentage the owner set.
    Returns (True, None) or (False, plain_error)."""
    parsed = None
    if percent is not None and str(percent).strip() != "":
        parsed = _decimal_or_none(percent)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_MATERIALITY_PERCENT
        ):
            return False, (
                "The materiality percentage must be a number "
                "above 0 and at most "
                f"{_decimal_text(MAX_ACK_MATERIALITY_PERCENT)}, "
                "or blank to clear it."
            )
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, "That acknowledgement is no longer active."
        if ack["rule"] not in NUMERIC_AGGREGATE_RULES:
            return False, (
                "A materiality percentage only applies to "
                "numeric aggregate warnings (a sum, balance, "
                "total band, or group sum)."
            )
        previous = ack["materiality_percent"]
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET materiality_percent = ? WHERE id = ?",
            (
                _decimal_text(parsed)
                if parsed is not None else None,
                ack_id,
            ),
        )
        _audit(
            conn,
            "warning_acknowledgement_materiality_set",
            "Warning acknowledgement materiality set",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_materiality_percent=previous,
            materiality_percent=(
                _decimal_text(parsed)
                if parsed is not None else None
            ),
        )
        return True, None


def backfill_legacy_acknowledgements(
    db_path, matcher, run_id, now=None
):
    """Record standard guards on legacy acknowledgements from
    the delivery just saved.

    The delivery itself was judged under the old unlimited
    terms; from the next delivery the recorded ceiling and
    deviation bound apply. Only fields still missing are
    filled, so values the owner set explicitly beforehand are
    kept. The update is conditional on the fields still being
    missing, so concurrent deliveries backfill once. Recorded
    guards stay provisional for ACK_BACKFILL_PROVISIONAL_DAYS:
    the owner can confirm, adjust, or roll back to unlimited,
    and silence auto-confirms with an alert. An
    acknowledgement the owner already rolled back is skipped:
    unlimited is then the explicit choice, not an oversight.
    Backfilling also clears any forced-review deadline.
    Returns one dict per acknowledgement backfilled, for the
    owner alert; the audit entry is written here, metadata
    only.
    """
    now_dt = now or datetime.now(timezone.utc)
    ack_info = getattr(matcher, "ack_info", None)
    if not ack_info:
        return []
    backfilled = []
    cadence_cache = {}
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for ack_id, info in ack_info.items():
            if not info.get("legacy"):
                continue
            ack = conn.execute(
                "SELECT a.*, d.user_id, d.workspace_id,"
                " d.name AS dataset_name"
                " FROM warning_acknowledgements a"
                " JOIN datasets d ON d.id = a.dataset_id"
                " WHERE a.id = ?",
                (ack_id,),
            ).fetchone()
            if ack is None or ack["revoked_at"]:
                continue
            if ack["backfill_declined_at"]:
                continue
            if ack["scope"] == "next_delivery":
                # It ends with this delivery; recording guards
                # for a next delivery that will never use it
                # would only confuse the alert.
                continue
            numeric = ack["rule"] in NUMERIC_AGGREGATE_RULES
            needs_volume = (
                ack["ceiling"] is None
                or ack["observed_count"] is None
            )
            needs_deviation = (
                numeric and ack["deviation_bound"] is None
            )
            if not needs_volume and not needs_deviation:
                continue
            # Provisional window scales with delivery cadence
            # so a monthly file gets a second delivery before
            # silence confirms limits learned from one file.
            if ack["dataset_id"] not in cadence_cache:
                cadence_cache[ack["dataset_id"]] = (
                    ack_cadence_windows(
                        db_path, ack["dataset_id"]
                    )
                )
            windows = cadence_cache[ack["dataset_id"]]
            provisional_days = windows["provisional_days"]
            provisional_basis = json.dumps(
                cadence_basis_snapshot(
                    windows, "provisional", now=now_dt
                )
            )
            provisional_until = (
                now_dt + timedelta(days=provisional_days)
            ).isoformat()
            matched = info.get("matched", 0)
            observed_count = (
                matched
                if ack["observed_count"] is None
                else ack["observed_count"]
            )
            ceiling = (
                ack_ceiling_for(matched)
                if ack["ceiling"] is None
                else ack["ceiling"]
            )
            observed_deviation = _decimal_or_none(
                ack["observed_deviation"]
            )
            deviation_bound = _decimal_or_none(
                ack["deviation_bound"]
            )
            bounds_by_group = ack["deviation_bounds_by_group"]
            if needs_deviation:
                deviations = info.get(
                    "backfill_deviations", {}
                )
                numeric_deviations = [
                    number for number in deviations.values()
                    if number is not None
                ]
                observed_deviation = max(
                    numeric_deviations, key=abs,
                    default=Decimal(0),
                )
                deviation_bound = ack_deviation_bound_for(
                    abs(observed_deviation)
                )
                if (
                    ack["rule"] == "group_sum_equals"
                    and ack["group_value"] is None
                ):
                    per_group = {
                        name: (
                            number
                            if number is not None
                            else Decimal(0),
                            ack_deviation_bound_for(
                                abs(
                                    number
                                    if number is not None
                                    else Decimal(0)
                                )
                            ),
                        )
                        for name, number in deviations.items()
                        if name is not None
                    }
                    bounds_by_group = (
                        _deviation_bounds_by_group_text(per_group)
                        if per_group else None
                    )
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " observed_count = ?, ceiling = ?,"
                " observed_deviation = ?, deviation_bound = ?,"
                " deviation_bounds_by_group = ?,"
                " backfilled_at = ?,"
                " backfill_provisional_until = ?,"
                " provisional_basis = ?,"
                " backfill_confirmed_at = NULL,"
                " review_deadline_at = NULL,"
                " review_basis = NULL,"
                " review_warned_at = NULL,"
                " review_paused_alerted_at = NULL,"
                " review_snoozed_at = NULL,"
                " review_snooze_reason = NULL"
                " WHERE id = ? AND revoked_at IS NULL"
                " AND backfill_declined_at IS NULL"
                " AND (ceiling IS NULL"
                "      OR observed_count IS NULL"
                "      OR (? AND deviation_bound IS NULL))",
                (
                    observed_count,
                    ceiling,
                    (
                        _decimal_text(observed_deviation)
                        if observed_deviation is not None
                        else None
                    ),
                    (
                        _decimal_text(deviation_bound)
                        if deviation_bound is not None
                        else None
                    ),
                    bounds_by_group,
                    now_dt.isoformat(),
                    provisional_until,
                    provisional_basis,
                    ack_id,
                    1 if numeric else 0,
                ),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack_id, "provisional",
                "provisional_recorded", provisional_basis,
                provisional_until, now_dt.isoformat(),
            )
            if ack["review_deadline_at"]:
                _record_snapshot_history(
                    conn, ack_id, "review",
                    "review_deadline_cleared",
                    ack["review_basis"],
                    ack["review_deadline_at"],
                    now_dt.isoformat(),
                )
            _audit(
                conn,
                "warning_acknowledgement_backfilled",
                "Legacy warning acknowledgement guards recorded",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack_id,
                run_id=run_id,
                observed_count=observed_count,
                ceiling=ceiling,
                deviation_bounded=deviation_bound is not None,
            )
            backfilled.append({
                "id": ack_id,
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "observed_count": observed_count,
                "ceiling": ceiling,
                "deviation_bound": (
                    _decimal_text(deviation_bound)
                    if deviation_bound is not None else None
                ),
                "provisional_until": provisional_until,
            })
    return backfilled


def _provisional_ack(conn, ack_id, dataset_id, user_id, now_iso):
    """(dataset row, ack row, error) for provisional actions."""
    row = _owned_dataset(conn, dataset_id, user_id)
    if row is None:
        return None, None, "Dataset not found."
    ack = conn.execute(
        "SELECT * FROM warning_acknowledgements"
        " WHERE id = ? AND dataset_id = ?",
        (ack_id, dataset_id),
    ).fetchone()
    if ack is None or not _ack_is_active(
        ack, row["current_contract_version_id"], now_iso
    ):
        return row, None, "That acknowledgement is no longer active."
    if not ack["backfill_provisional_until"]:
        return row, None, (
            "That acknowledgement has no provisional recorded "
            "limits to review."
        )
    return row, ack, None


def confirm_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner confirms provisional recorded guards as final.
    Returns (True, None) or (False, plain_error). Audited."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_confirmed", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_confirmed",
            "Provisional acknowledgement limits confirmed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            ceiling=ack["ceiling"],
            deviation_bounded=ack["deviation_bound"] is not None,
        )
        return True, None


def adjust_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id,
    ceiling=None, deviation_bound=None, now=None,
):
    """Owner replaces provisional recorded guards with explicit
    values (either may be set; at least one is required) and
    confirms them in the same action. Unlike the raise
    routes, adjusting may lower a limit the backfill recorded
    from an anomalous delivery. Audited with the values set.
    Returns (True, None) or (False, plain_error)."""
    if ceiling is None and deviation_bound is None:
        return False, (
            "Enter a ceiling, a deviation bound, or both to "
            "adjust the provisional limits."
        )
    if ceiling is not None and (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or ceiling < 1
        or ceiling > MAX_ACK_CEILING
    ):
        return False, (
            f"The ceiling must be a whole number between 1 and "
            f"{MAX_ACK_CEILING:,}."
        )
    parsed_bound = None
    if deviation_bound is not None:
        parsed_bound = _decimal_or_none(deviation_bound)
        if (
            parsed_bound is None
            or parsed_bound <= 0
            or parsed_bound > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The deviation bound must be a number above 0 "
                "and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}."
            )
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        if (
            parsed_bound is not None
            and ack["rule"] not in NUMERIC_AGGREGATE_RULES
        ):
            return False, (
                "That acknowledgement has no deviation bound "
                "to adjust."
            )
        new_ceiling = (
            ceiling if ceiling is not None else ack["ceiling"]
        )
        new_bound = (
            _decimal_text(parsed_bound)
            if parsed_bound is not None
            else ack["deviation_bound"]
        )
        per_group = _parse_deviation_bounds_by_group(
            ack["deviation_bounds_by_group"]
        )
        bounds_by_group = ack["deviation_bounds_by_group"]
        if parsed_bound is not None and per_group:
            # The adjusted bound caps every group but never
            # raises one: a group recorded tighter than the
            # adjusted value keeps its tighter bound, so
            # adjusting cannot silently loosen any group.
            bounds_by_group = _deviation_bounds_by_group_text({
                name: (observed, min(bound, parsed_bound))
                for name, (observed, bound)
                in per_group.items()
            })
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " ceiling = ?, deviation_bound = ?,"
            " deviation_bounds_by_group = ?,"
            " backfill_provisional_until = NULL,"
            " backfill_confirmed_at = ? WHERE id = ?",
            (
                new_ceiling,
                new_bound,
                bounds_by_group,
                now_iso,
                ack_id,
            ),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_adjusted", ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_adjusted",
            "Provisional acknowledgement limits adjusted",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            ceiling=new_ceiling,
            previous_deviation_bound=ack["deviation_bound"],
            deviation_bound=new_bound,
        )
        return True, None


def rollback_backfill_acknowledgement(
    db_path, ack_id, dataset_id, user_id, now=None
):
    """Owner rolls provisional recorded guards back to
    unlimited. The acknowledgement stays active on the old
    terms and later deliveries do not re-record guards: the
    decline is explicit and audited. Returns (True, None) or
    (False, plain_error)."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row, ack, error = _provisional_ack(
            conn, ack_id, dataset_id, user_id, now_iso
        )
        if error:
            return False, error
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " observed_count = NULL, ceiling = NULL,"
            " observed_deviation = NULL,"
            " deviation_bound = NULL,"
            " deviation_bounds_by_group = NULL,"
            " materiality_percent = NULL,"
            " backfilled_at = NULL,"
            " backfill_provisional_until = NULL,"
            " provisional_basis = NULL,"
            " backfill_declined_at = ? WHERE id = ?",
            (now_iso, ack_id),
        )
        _record_snapshot_history(
            conn, ack_id, "provisional",
            "provisional_rolled_back",
            ack["provisional_basis"],
            ack["backfill_provisional_until"], now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_backfill_rolled_back",
            "Provisional acknowledgement limits rolled back",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            previous_ceiling=ack["ceiling"],
            previous_deviation_bound=ack["deviation_bound"],
        )
        return True, None


def provisional_backfills_expiring(db_path, now=None, days=3):
    """Provisional recorded guards whose auto-confirm date
    falls within the next days, for the reminder alert."""
    now = now or datetime.now(timezone.utc)
    until = (now + timedelta(days=days)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.name AS dataset_name"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until > ?"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now.isoformat(), until),
        ).fetchall()
    return [dict(row) for row in rows]


def confirm_expired_provisional_backfills(db_path, now=None):
    """Auto-confirm provisional guards whose review window has
    passed. Returns one dict per acknowledgement confirmed,
    for the owner alert; audited here, metadata only. Sample
    datasets are excluded like other acknowledgement alerts.
    """
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    confirmed = []
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT a.*, d.user_id, d.workspace_id,"
            " d.name AS dataset_name, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE a.backfill_provisional_until IS NOT NULL"
            " AND a.backfill_provisional_until <= ?"
            " AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND d.archived_at IS NULL"
            " ORDER BY a.id",
            (now_iso,),
        ).fetchall()
        for ack in rows:
            if _is_sample_contract_json(ack["contract_json"]):
                continue
            cur = conn.execute(
                "UPDATE warning_acknowledgements SET"
                " backfill_provisional_until = NULL,"
                " backfill_confirmed_at = ?"
                " WHERE id = ?"
                " AND backfill_provisional_until IS NOT NULL"
                " AND backfill_provisional_until <= ?",
                (now_iso, ack["id"], now_iso),
            )
            if cur.rowcount == 0:
                continue
            _record_snapshot_history(
                conn, ack["id"], "provisional",
                "provisional_auto_confirmed",
                ack["provisional_basis"],
                ack["backfill_provisional_until"], now_iso,
            )
            _audit(
                conn,
                "warning_acknowledgement_backfill_auto_confirmed",
                "Provisional acknowledgement limits "
                "auto-confirmed",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                ceiling=ack["ceiling"],
                deviation_bounded=(
                    ack["deviation_bound"] is not None
                ),
            )
            confirmed.append({
                "id": ack["id"],
                "dataset_id": ack["dataset_id"],
                "dataset_name": ack["dataset_name"],
                "column_name": ack["column_name"],
                "rule": ack["rule"],
                "ceiling": ack["ceiling"],
                "deviation_bound": ack["deviation_bound"],
            })
    return confirmed


def set_ack_review_deadline(
    db_path, ack_id, deadline_iso, basis=None
):
    """Stamp a forced-review deadline once, with the cadence
    basis snapshot behind it. Returns True when this call
    set it."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ?, review_basis = ?"
            " WHERE id = ? AND review_deadline_at IS NULL"
            " AND revoked_at IS NULL AND consumed_at IS NULL",
            (
                deadline_iso,
                json.dumps(basis) if basis else None,
                ack_id,
            ),
        )
        if cur.rowcount > 0:
            _record_snapshot_history(
                conn, ack_id, "review",
                "review_deadline_set", basis, deadline_iso,
                _utc_now(),
            )
        return cur.rowcount > 0


def mark_ack_review_alerted(db_path, ack, kind, now=None):
    """Record one forced-review alert (warned or paused)
    exactly once. Returns True when this call marked it.
    The pause is audited; the warning is an alert only."""
    column = {
        "review_warned": "review_warned_at",
        "review_paused": "review_paused_alerted_at",
    }[kind]
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            f"UPDATE warning_acknowledgements SET {column} = ?"
            f" WHERE id = ? AND {column} IS NULL",
            (now_iso, ack["id"]),
        )
        if cur.rowcount == 0:
            return False
        if kind == "review_paused":
            _audit(
                conn,
                "warning_acknowledgement_review_paused",
                "Legacy warning acknowledgement paused at "
                "its review deadline",
                ack["user_id"],
                ack["workspace_id"],
                ack["dataset_id"],
                acknowledgement_id=ack["id"],
                scope=ack["scope"],
            )
        return True


def snooze_ack_review_deadline(
    db_path, ack_id, dataset_id, user_id, reason, now=None
):
    """Snooze one forced-review deadline once, for one cadence
    window, with the owner's reason recorded on the
    acknowledgement (never in alerts or audit metadata).
    Extends from the later of now and the current deadline, so
    snoozing a paused acknowledgement resumes it. Returns
    (True, new_deadline_iso) or (False, plain_error)."""
    reason = (reason or "").strip()
    if not reason:
        return False, (
            "Enter a short reason for snoozing this review "
            "deadline."
        )
    if len(reason) > 200:
        return False, (
            "Keep the snooze reason to 200 characters or fewer."
        )
    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        ack = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ? AND dataset_id = ?",
            (ack_id, dataset_id),
        ).fetchone()
        if ack is None or not _ack_is_active(
            ack, row["current_contract_version_id"], now_iso
        ):
            return False, (
                "That acknowledgement is no longer active."
            )
        if not ack["review_deadline_at"] or not ack_is_legacy(
            dict(ack)
        ):
            return False, (
                "That acknowledgement has no review deadline "
                "to snooze."
            )
        if ack["review_snoozed_at"]:
            return False, (
                "This review deadline was already snoozed "
                "once. Set explicit limits, deliver a real "
                "file, or archive the dataset instead."
            )
        windows = ack_cadence_windows(db_path, dataset_id)
        window_days = windows["review_days"]
        review_basis = json.dumps(
            cadence_basis_snapshot(
                windows, "review", now=now_dt
            )
        )
        base = max(now_iso, ack["review_deadline_at"])
        new_deadline = (
            datetime.fromisoformat(base)
            + timedelta(days=window_days)
        ).isoformat()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = ?,"
            " review_basis = ?,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL,"
            " review_snoozed_at = ?,"
            " review_snooze_reason = ?"
            " WHERE id = ? AND review_snoozed_at IS NULL"
            " AND review_deadline_at IS NOT NULL",
            (
                new_deadline, review_basis, now_iso, reason,
                ack_id,
            ),
        )
        if cur.rowcount == 0:
            return False, (
                "This review deadline was already snoozed "
                "once."
            )
        _record_snapshot_history(
            conn, ack_id, "review", "review_snoozed",
            review_basis, new_deadline, now_iso,
        )
        _audit(
            conn,
            "warning_acknowledgement_review_snoozed",
            "Legacy warning acknowledgement review deadline "
            "snoozed",
            user_id,
            row["workspace_id"],
            dataset_id,
            acknowledgement_id=ack_id,
            snooze_window_days=window_days,
        )
        return True, new_deadline


def clear_ack_review_deadline(db_path, ack, now=None):
    """Clear a forced-review deadline because the dataset
    stopped being scheduled-only (schedule disabled or a
    source URL set), so a real delivery can record limits
    again. Audited; returns True when this call cleared it.
    The snooze marker is kept, so toggling configuration
    cannot mint a fresh snooze. A paused acknowledgement is
    never cleared this way: the pause persists until
    explicit limits, a real delivery, or a snooze."""
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(
            "SELECT review_deadline_at, review_basis"
            " FROM warning_acknowledgements WHERE id = ?",
            (ack["id"],),
        ).fetchone()
        cur = conn.execute(
            "UPDATE warning_acknowledgements SET"
            " review_deadline_at = NULL,"
            " review_basis = NULL,"
            " review_warned_at = NULL,"
            " review_paused_alerted_at = NULL"
            " WHERE id = ? AND review_deadline_at IS NOT NULL"
            " AND review_deadline_at > ?",
            (ack["id"], _utc_now()),
        )
        if cur.rowcount == 0:
            return False
        _record_snapshot_history(
            conn, ack["id"], "review",
            "review_deadline_cleared",
            before["review_basis"] if before else None,
            before["review_deadline_at"] if before else None,
            _utc_now(),
        )
        _audit(
            conn,
            "warning_acknowledgement_review_deadline_cleared",
            "Legacy warning acknowledgement review deadline "
            "cleared",
            ack["user_id"],
            ack["workspace_id"],
            ack["dataset_id"],
            acknowledgement_id=ack["id"],
        )
        return True


def set_dataset_archived(
    db_path, dataset_id, user_id, archived, now=None
):
    """Archive or unarchive a dataset. Archiving keeps all
    data and stops scheduling, freshness and acknowledgement
    lifecycle alerts. Review deadlines and provisional
    windows freeze: unarchiving shifts them by the archived
    duration, so remaining time is preserved and archive
    cycles cannot mint fresh windows or snoozes. Owner only,
    audited. Returns (True, None) or (False, plain_error)."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        if archived and row["archived_at"]:
            return False, "That dataset is already archived."
        if not archived and not row["archived_at"]:
            return False, "That dataset is not archived."
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (now_iso if archived else None, dataset_id),
        )
        if not archived and row["archived_at"]:
            frozen = (
                datetime.fromisoformat(now_iso)
                - datetime.fromisoformat(row["archived_at"])
            )
            if frozen.total_seconds() > 0:
                for column in (
                    "review_deadline_at",
                    "backfill_provisional_until",
                ):
                    rows = conn.execute(
                        f"SELECT id, {column} AS stamp"
                        " FROM warning_acknowledgements"
                        f" WHERE dataset_id = ?"
                        f" AND {column} IS NOT NULL",
                        (dataset_id,),
                    ).fetchall()
                    for ack_row in rows:
                        shifted = (
                            datetime.fromisoformat(
                                ack_row["stamp"]
                            )
                            + frozen
                        ).isoformat()
                        conn.execute(
                            "UPDATE warning_acknowledgements"
                            f" SET {column} = ? WHERE id = ?",
                            (shifted, ack_row["id"]),
                        )
        _audit(
            conn,
            "dataset_archived" if archived
            else "dataset_unarchived",
            "Dataset archived" if archived
            else "Dataset unarchived",
            user_id,
            row["workspace_id"],
            dataset_id,
        )
        return True, None


def set_ack_aggregate_deviation_cap(
    db_path, dataset_id, user_id, cap
):
    """Set or clear (cap None) the dataset cap on total
    acknowledged absolute deviation per delivery. Owner only,
    audit-logged with the values set. Clearing returns to the
    derived default. Returns (True, None) or
    (False, plain_error)."""
    parsed = None
    if cap is not None:
        parsed = _decimal_or_none(cap)
        if (
            parsed is None
            or parsed <= 0
            or parsed > MAX_ACK_DEVIATION_BOUND
        ):
            return False, (
                "The dataset aggregate deviation cap must be "
                "a number above 0 and at most "
                f"{_decimal_text(MAX_ACK_DEVIATION_BOUND)}, "
                "or blank for the derived default."
            )
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return False, "Dataset not found."
        previous = row["ack_aggregate_deviation_cap"]
        value = (
            _decimal_text(parsed) if parsed is not None else None
        )
        conn.execute(
            "UPDATE datasets"
            " SET ack_aggregate_deviation_cap = ?"
            " WHERE id = ?",
            (value, dataset_id),
        )
        _audit(
            conn,
            "warning_acknowledgement_aggregate_deviation_cap_set",
            "Dataset acknowledgement aggregate deviation "
            "cap set",
            user_id,
            row["workspace_id"],
            dataset_id,
            previous_aggregate_deviation_cap=previous,
            aggregate_deviation_cap=value,
        )
        return True, None


def ack_review_queue(db_path, user_id, now=None):
    """Acknowledgements awaiting an owner decision, per
    dataset, for the digest review queue: provisional
    recorded limits awaiting confirm, adjust, or rollback,
    and legacy acknowledgements with a forced-review
    deadline (paused ones counted apart). Returns
    {dataset_id: {provisional, review_deadline,
    review_paused, earliest_deadline}}."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, d.contract_json"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " AND (a.backfill_provisional_until IS NOT NULL"
            "      OR a.review_deadline_at IS NOT NULL)"
            " AND d.archived_at IS NULL"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        if _is_sample_contract_json(row["contract_json"]):
            continue
        entry = result.setdefault(row["dataset_id"], {
            "provisional": 0,
            "review_deadline": 0,
            "review_paused": 0,
            "earliest_deadline": None,
        })
        deadlines = []
        if row["backfill_provisional_until"]:
            entry["provisional"] += 1
            deadlines.append(row["backfill_provisional_until"])
        if row["review_deadline_at"] and ack_is_legacy(row):
            if ack_review_paused(row, now_iso):
                entry["review_paused"] += 1
            else:
                entry["review_deadline"] += 1
            deadlines.append(row["review_deadline_at"])
        for deadline in deadlines:
            if (
                entry["earliest_deadline"] is None
                or deadline < entry["earliest_deadline"]
            ):
                entry["earliest_deadline"] = deadline
    return {
        dataset_id: entry
        for dataset_id, entry in result.items()
        if entry["provisional"]
        or entry["review_deadline"]
        or entry["review_paused"]
    }


def near_ceiling_acknowledgements(db_path, user_id, now=None):
    """Active acknowledgements whose latest matched volume is
    within the near-ceiling share of their ceiling, per dataset,
    for the digest. Returns {dataset_id: [entry, ...]} with the
    numbers shown; sample datasets are excluded by the caller."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.* FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.ceiling IS NOT NULL"
            " AND a.last_matched_count IS NOT NULL"
            " AND (a.expires_at IS NULL OR a.expires_at > ?)"
            " ORDER BY a.dataset_id, a.id",
            (user_id, now_iso),
        ).fetchall()
    result = {}
    for row in rows:
        entry = dict(row)
        if ack_near_ceiling(entry):
            result.setdefault(entry["dataset_id"], []).append(entry)
    return result


def upcoming_ack_expiries(db_path, user_id, now=None, days=7):
    """Active acknowledgements expiring within the next days,
    per dataset, for the digest. Returns {dataset_id: count}."""
    now_dt = now or datetime.now(timezone.utc)
    horizon = (now_dt + timedelta(days=days)).isoformat()
    now_iso = now_dt.isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT a.dataset_id, COUNT(*) AS n"
            " FROM warning_acknowledgements a"
            " JOIN datasets d ON d.id = a.dataset_id"
            " WHERE d.user_id = ? AND a.revoked_at IS NULL"
            " AND a.consumed_at IS NULL"
            " AND a.contract_version_id"
            "     = d.current_contract_version_id"
            " AND a.expires_at IS NOT NULL"
            " AND a.expires_at > ? AND a.expires_at <= ?"
            " GROUP BY a.dataset_id",
            (user_id, now_iso, horizon),
        ).fetchall()
    return {row["dataset_id"]: row["n"] for row in rows}


def latest_warning_groups(db_path, dataset_id, limit=50):
    """Warning groups on the latest run, for acknowledge forms.

    Grouped by column, rule, exact value, group identity, and
    acknowledged mark from the retained violation list. When the
    run's list was truncated
    the groups may be partial; the run row says so and the page
    discloses it. Returns (run_id, groups, truncated)."""
    with _connect(db_path) as conn:
        latest = conn.execute(
            "SELECT id, violation_metadata_json FROM runs"
            " WHERE dataset_id = ? ORDER BY created_at DESC, id DESC"
            " LIMIT 1",
            (dataset_id,),
        ).fetchone()
        if latest is None:
            return None, [], False
        rows = conn.execute(
            """
            SELECT column_name AS column, rule, value, acknowledged,
                   group_value, group_by, rule_fingerprint,
                   COUNT(*) AS count
            FROM violations
            WHERE run_id = ? AND severity = 'warning'
            GROUP BY column_name, rule, value, acknowledged,
                     group_value, group_by, rule_fingerprint
            ORDER BY acknowledged, count DESC, column_name, rule, value
            LIMIT ?
            """,
            (latest["id"], limit),
        ).fetchall()
    truncated = False
    if latest["violation_metadata_json"]:
        truncated = bool(
            json.loads(latest["violation_metadata_json"]).get(
                "violations_truncated"
            )
        )
    groups = []
    for row in rows:
        group = dict(row)
        group["acknowledged"] = bool(group["acknowledged"])
        group["run_id"] = latest["id"]
        groups.append(group)
    # The violation flag is a run-time snapshot: a warning
    # acknowledged after that run still offered an Acknowledge
    # button, and resubmitting only earned an overlap error.
    # Mark groups an active acknowledgement already covers.
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        dataset = conn.execute(
            "SELECT current_contract_version_id FROM datasets"
            " WHERE id = ?", (dataset_id,)).fetchone()
        acks = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ?", (dataset_id,)).fetchall()
    version = (dataset["current_contract_version_id"]
               if dataset else None)
    active = [ack for ack in acks
              if _ack_status(ack, version, now_iso) == "active"]
    for group in groups:
        if group["acknowledged"]:
            continue
        for ack in active:
            if (ack["column_name"] or "") != (group["column"] or ""):
                continue
            if ack["rule"] != group["rule"]:
                continue
            if ack["value"] is not None and \
                    ack["value"] != group["value"]:
                continue
            if ack["group_value"] is not None and \
                    ack["group_value"] != group["group_value"]:
                continue
            group["acknowledged"] = True
            break
    return latest["id"], groups, truncated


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



# --- Webhook signing secrets (track DA) ---
#
# A signing secret cannot be stored as a plain hash the way
# an API key is: the server needs the secret itself to
# compute each delivery signature. It is encrypted at rest
# under a subkey derived from the app secret, with a hashed
# fingerprint for identification. The raw secret is shown
# once at generation and never rendered, exported, or
# logged again. Without DATAWATCH_SECRET the encryption
# key is per-process, matching the ephemeral session
# secret, so a restart makes stored secrets undecryptable
# and deliveries pause until rotation. Track DC adds
# rotation overlap: the previous secret, encrypted the
# same way, keeps signing beside the new one until an
# owner-chosen window ends or the owner ends it early.

_EPHEMERAL_SIGNING_SALT = secrets.token_bytes(32)


def _signing_keys():
    """Separate encryption and MAC subkeys (track DA
    review), domain-separated from every other use of
    the app secret."""
    secret = os.environ.get("DATAWATCH_SECRET", "")
    root = (secret.encode("utf-8") if secret
            else _EPHEMERAL_SIGNING_SALT)
    derive = lambda label: hmac.new(
        root, label, hashlib.sha256).digest()
    return (
        derive(b"datawatch/webhook-signing-encryption/key/v1"),
        derive(b"datawatch/webhook-signing-mac/key/v1"),
    )


def _signing_keystream(key, nonce, length):
    out = b""
    counter = 0
    while len(out) < length:
        out += hmac.new(
            key, b"stream" + nonce
            + counter.to_bytes(4, "big"),
            hashlib.sha256).digest()
        counter += 1
    return out[:length]


def _encrypt_signing_secret(raw, dataset_id,
                            slot="current"):
    enc_key, mac_key = _signing_keys()
    nonce = secrets.token_bytes(16)
    plain = raw.encode("utf-8")
    stream = _signing_keystream(enc_key, nonce, len(plain))
    cipher = bytes(a ^ b for a, b in zip(plain, stream))
    # AAD binds the ciphertext to its dataset and slot
    # (track DC review), so a row transplanted to
    # another dataset, or a previous secret swapped
    # into the current slot, cannot decrypt.
    mac = hmac.new(
        mac_key,
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher,
        hashlib.sha256).digest()
    encode = lambda part: base64.urlsafe_b64encode(
        part).decode("ascii").rstrip("=")
    return ".".join(
        ("v1", encode(nonce), encode(cipher), encode(mac)))


def _decrypt_signing_secret(stored, dataset_id,
                            slot="current"):
    try:
        version, nonce_s, cipher_s, mac_s = stored.split(".")
        if version != "v1":
            return None
        decode = lambda part: base64.urlsafe_b64decode(
            part + "=" * (-len(part) % 4))
        nonce, cipher, mac = (
            decode(nonce_s), decode(cipher_s), decode(mac_s))
    except (ValueError, AttributeError):
        return None
    enc_key, mac_key = _signing_keys()
    candidates = [
        b"mac" + str(dataset_id).encode("ascii")
        + b"." + slot.encode("ascii")
        + b"." + nonce + cipher]
    if slot == "current":
        # Secrets stored before slot binding (track
        # DA) carry dataset-only AAD; they still
        # decrypt as current and gain slot binding
        # at the next rotation.
        candidates.append(
            b"mac" + str(dataset_id).encode("ascii")
            + b"." + nonce + cipher)
    if not any(hmac.compare_digest(
            mac,
            hmac.new(mac_key, material,
                     hashlib.sha256).digest())
            for material in candidates):
        return None
    stream = _signing_keystream(enc_key, nonce, len(cipher))
    try:
        return bytes(
            a ^ b for a, b in zip(cipher, stream)
        ).decode("utf-8")
    except UnicodeDecodeError:
        return None


def signing_secret_fingerprint(raw):
    return hashlib.sha256(
        raw.encode("utf-8")).hexdigest()[:12]


SIGNING_OVERLAP_CHOICES = (0, 3600, 86400, 604800)


class SigningStateChanged(Exception):
    """The signing state changed under a transition
    (track DC review): a concurrent rotate, revoke,
    or end-overlap won, so this attempt must refuse
    plainly instead of overwriting the winner."""


_SIGNING_ANY = object()


def _signing_moment(now):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, str):
        parsed = datetime.fromisoformat(now)
    else:
        parsed = now
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ensure_signing_columns(conn):
    # Databases created before track DC gain the
    # overlap columns on first signing access, so a
    # deploy never waits on a separate migration.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_signing_secrets'"
    ).fetchone():
        return False
    columns = [row["name"] for row in conn.execute(
        "PRAGMA table_info(webhook_signing_secrets)")]
    for column in ("previous_secret_enc",
                   "previous_fingerprint",
                   "overlap_until"):
        if column not in columns:
            try:
                conn.execute(
                    "ALTER TABLE webhook_signing_secrets"
                    f" ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                # A concurrent first access added it;
                # migration is idempotent, proceed
                # (track DC review).
                columns = [row["name"] for row in
                           conn.execute(
                               "PRAGMA table_info("
                               "webhook_signing_secrets)")]
                if column not in columns:
                    raise
    return True


def _purge_expired_overlap(conn, dataset_id, moment):
    """Clear a previous secret whose overlap window
    has ended, audited once. The conditional update
    is the claim, so concurrent readers cannot audit
    the same expiry twice (track DC)."""
    row = conn.execute(
        "SELECT previous_fingerprint, overlap_until"
        " FROM webhook_signing_secrets"
        " WHERE dataset_id = ?", (dataset_id,),
    ).fetchone()
    if (row is None or not row["overlap_until"]
            or row["overlap_until"] > moment.isoformat()):
        return False
    cur = conn.execute(
        "UPDATE webhook_signing_secrets SET"
        " previous_secret_enc = NULL,"
        " previous_fingerprint = NULL,"
        " overlap_until = NULL"
        " WHERE dataset_id = ? AND overlap_until = ?"
        " AND previous_fingerprint IS ?",
        (dataset_id, row["overlap_until"],
         row["previous_fingerprint"]))
    if cur.rowcount:
        _audit(
            conn, "webhook_signing_overlap_expired",
            "Webhook signing overlap ended at its "
            "scheduled time",
            dataset_id=dataset_id,
            previous_fingerprint=(
                row["previous_fingerprint"]),
            overlap_until=row["overlap_until"])
    return cur.rowcount > 0


def _ensure_signing_purge_meta(conn):
    # Last daily purge run (track DJ) plus the
    # in-flight run record (track DL), created
    # lazily so databases from before these tracks
    # gain it on first purge or ops read.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS"
        " signing_overlap_purge_meta ("
        " id INTEGER PRIMARY KEY CHECK (id = 1),"
        " last_run_at TEXT,"
        " last_count INTEGER NOT NULL DEFAULT 0,"
        " run_started_at TEXT,"
        " run_batches INTEGER NOT NULL DEFAULT 0,"
        " run_purged INTEGER NOT NULL DEFAULT 0,"
        " run_retries INTEGER NOT NULL DEFAULT 0,"
        " run_token TEXT, run_progress_at TEXT,"
        " run_reset_date TEXT,"
        " last_interrupted_at TEXT,"
        " last_interrupted_purged INTEGER)")
    for column, ddl in (
            ("run_started_at", "TEXT"),
            ("run_batches",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_purged",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_retries",
             "INTEGER NOT NULL DEFAULT 0"),
            ("run_token", "TEXT"),
            ("run_progress_at", "TEXT"),
            ("run_reset_date", "TEXT"),
            ("last_interrupted_at", "TEXT"),
            ("last_interrupted_purged", "INTEGER")):
        _add_column_if_missing(
            conn, "signing_overlap_purge_meta",
            column, ddl)


def _record_signing_purge_start(conn, moment, retry):
    # Persisted in its own transaction before any
    # batch work (track DL), so a crash after some
    # batches commit still leaves a partial record
    # instead of looking like the purge never ran.
    # The start is an ownership claim (track DL
    # review): a run whose heartbeat is fresh owns
    # the record, and a second purge (daily, retry,
    # another replica, a restart) refuses instead
    # of overwriting its counters. Only the owning
    # token may write progress or completion. A
    # retry increments the retry count atomically
    # in this claim, before any batch work, and
    # keeps the cumulative batches/purged of the
    # logical run. A fresh run resets retries only
    # once per scheduled date, so a restart or a
    # repeated daily fire cannot reset the bound.
    # Returns (token, base_batches, base_purged),
    # or None when another run owns the record.
    _ensure_signing_purge_meta(conn)
    row = conn.execute(
        "SELECT * FROM signing_overlap_purge_meta"
        " WHERE id = 1").fetchone()
    row = dict(row) if row is not None else {}
    if row.get("run_started_at"):
        heartbeat = row.get("run_progress_at") \
            or row["run_started_at"]
        try:
            age = (moment - _signing_moment(
                heartbeat)).total_seconds()
        except (TypeError, ValueError):
            age = None
        if age is not None and age <= \
                SIGNING_PURGE_INTERRUPTED_SECONDS:
            return None
    today = moment.date().isoformat()
    if retry:
        retries = (row.get("run_retries") or 0) + 1
        base_batches = row.get("run_batches") or 0
        base_purged = row.get("run_purged") or 0
        reset_date = row.get("run_reset_date")
        interrupted_at = row.get("run_started_at")
        interrupted_purged = base_purged
    else:
        retries = (0 if row.get("run_reset_date")
                   != today
                   else row.get("run_retries") or 0)
        base_batches = 0
        base_purged = 0
        reset_date = today
        interrupted_at = row.get(
            "last_interrupted_at")
        interrupted_purged = row.get(
            "last_interrupted_purged")
    token = secrets.token_hex(8)
    conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at,"
        "  run_reset_date, last_interrupted_at,"
        "  last_interrupted_purged)"
        " VALUES (1, '', 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " run_started_at = excluded.run_started_at,"
        " run_batches = excluded.run_batches,"
        " run_purged = excluded.run_purged,"
        " run_retries = excluded.run_retries,"
        " run_token = excluded.run_token,"
        " run_progress_at = excluded.run_progress_at,"
        " run_reset_date = excluded.run_reset_date,"
        " last_interrupted_at ="
        "  excluded.last_interrupted_at,"
        " last_interrupted_purged ="
        "  excluded.last_interrupted_purged",
        (moment.isoformat(), base_batches,
         base_purged, retries, token,
         moment.isoformat(), reset_date,
         interrupted_at, interrupted_purged))
    return token, base_batches, base_purged


def _record_signing_purge_progress(conn, token,
                                   batches, purged,
                                   moment):
    # Written inside the batch transaction (track
    # DL), so progress commits atomically with the
    # batch it counts and a rolled-back batch is
    # never claimed. The heartbeat moves with it,
    # so interrupted means no progress, not merely
    # a long run (track DL review). Only the
    # owning token may write.
    cur = conn.execute(
        "UPDATE signing_overlap_purge_meta SET"
        " run_batches = ?, run_purged = ?,"
        " run_progress_at = ?"
        " WHERE id = 1 AND run_token = ?",
        (batches, purged, moment.isoformat(), token))
    if not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")


def _record_signing_purge_run(conn, moment, count,
                              token=None):
    _ensure_signing_purge_meta(conn)
    cur = conn.execute(
        "INSERT INTO signing_overlap_purge_meta"
        " (id, last_run_at, last_count,"
        "  run_started_at, run_batches, run_purged,"
        "  run_retries, run_token, run_progress_at)"
        " VALUES (1, ?, ?, NULL, 0, 0, 0, NULL, NULL)"
        " ON CONFLICT(id) DO UPDATE SET"
        " last_run_at = excluded.last_run_at,"
        " last_count = excluded.last_count,"
        " run_started_at = NULL, run_batches = 0,"
        " run_purged = 0, run_retries = 0,"
        " run_token = NULL, run_progress_at = NULL"
        + (" WHERE signing_overlap_purge_meta"
           ".run_token = ?" if token else ""),
        (moment.isoformat(), count)
        + ((token,) if token else ()))
    if token and not cur.rowcount:
        raise RuntimeError(
            "signing purge ownership lost")


# Bounded batches per purge transaction (track DF).
SIGNING_PURGE_BATCH = 100
# A purge normally finishes in seconds. A started
# run with no batch progress for ten minutes was
# interrupted, not merely slow (track DL).
SIGNING_PURGE_INTERRUPTED_SECONDS = 600
# Hourly retries of an interrupted purge stop
# after three, so a purge that crashes every time
# cannot spin forever; the next daily run starts
# fresh (track DL).
SIGNING_PURGE_MAX_RETRIES = 3


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Clear every previous signing secret whose
    overlap window has ended, audited once each
    (track DF). Dormant datasets used to keep the
    encrypted previous secret until their next
    signing access; the scheduler runs this daily
    so expiry removes it on schedule. Active
    overlaps are untouched. Returns the count
    purged by this attempt. The run time and
    count are persisted (track DJ) even when
    nothing was expired, so the ops page can tell
    a quiet purge from a scheduler that stopped
    running. The start and per-batch progress are
    persisted too (track DL): a crash after some
    batches commit leaves a partial record the
    ops page can name and the scheduler can retry
    within the hour, bounded, instead of no
    record at all. The expiry cutoff is fixed at
    the run start, so scope never expands
    mid-run. A second purge while one owns the
    record with a fresh heartbeat refuses and
    returns 0."""
    moment = _signing_moment(now)
    purged = 0
    batches = 0
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            # No signing table: counts stay
            # unavailable and no run is recorded,
            # so a missing table is never masked
            # by a fresh purge time (track DJ).
            # The ops page names the missing
            # table as needing operator
            # attention, so this is not silent.
            return 0
        claim = _record_signing_purge_start(
            conn, moment, retry)
    if claim is None:
        return 0
    token, base_batches, base_purged = claim
    # Bounded batches, each its own transaction
    # (track DF review): a large backlog never holds
    # the write lock against rotations for long, and
    # one bad row cannot roll back every purge.
    while True:
        with _connect(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            dataset_ids = [row["dataset_id"] for row in
                           conn.execute(
                "SELECT dataset_id"
                " FROM webhook_signing_secrets"
                " WHERE overlap_until IS NOT NULL"
                " AND overlap_until <= ?"
                " ORDER BY overlap_until LIMIT ?",
                (moment.isoformat(),
                 SIGNING_PURGE_BATCH))]
            if not dataset_ids:
                # Completion count is cumulative
                # across retries of the logical
                # run (track DL review), so a
                # crash after the final batch
                # cannot record a misleading zero.
                _record_signing_purge_run(
                    conn, moment,
                    base_purged + purged, token)
                return purged
            for dataset_id in dataset_ids:
                if _purge_expired_overlap(
                        conn, dataset_id, moment):
                    purged += 1
            batches += 1
            _record_signing_purge_progress(
                conn, token, base_batches + batches,
                base_purged + purged, moment)


def signing_overlap_counts(db_path, now=None):
    """Active and expired-pending-purge overlap
    counts for the ops page (track DF), counts
    only, never fingerprints or secrets. None
    when the signing table or overlap columns are
    missing, so the page says unavailable instead
    of a misleading zero (track DF review)."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'webhook_signing_secrets'"
        ).fetchone():
            return None
        columns = [row["name"] for row in conn.execute(
            "PRAGMA table_info("
            "webhook_signing_secrets)")]
        if "overlap_until" not in columns:
            return None
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN overlap_until > ?"
            "   THEN 1 ELSE 0 END) AS active,"
            " SUM(CASE WHEN overlap_until <= ?"
            "   THEN 1 ELSE 0 END) AS expired"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL"
            " AND overlap_until IS NOT NULL",
            (moment.isoformat(), moment.isoformat()),
        ).fetchone()
    return {"active": row["active"] or 0,
            "expired_pending": row["expired"] or 0}


# A daily purge that has not run for over a day
# and a half while expired secrets wait means the
# scheduler is stuck, not merely between runs
# (track DJ).
SIGNING_PURGE_STUCK_SECONDS = 36 * 3600


def signing_overlap_purge_status(db_path, now=None):
    """Overlap counts plus purge visibility for
    the ops page (track DJ): oldest expired age,
    last purge run time and count, and whether
    the scheduler looks stuck. Counts and times
    only, never fingerprints or secrets. None
    when the signing table or overlap columns
    are missing, matching signing_overlap_counts,
    so the page says unavailable instead of a
    misleading zero."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        # One read snapshot (track DJ review), so
        # counts and heartbeat cannot straddle a
        # purge commit.
        conn.execute("BEGIN")
        if not conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'webhook_signing_secrets'"
        ).fetchone():
            return None
        columns = [row["name"] for row in conn.execute(
            "PRAGMA table_info("
            "webhook_signing_secrets)")]
        if "overlap_until" not in columns:
            return None
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN overlap_until > ?"
            "   THEN 1 ELSE 0 END) AS active,"
            " SUM(CASE WHEN overlap_until <= ?"
            "   THEN 1 ELSE 0 END) AS expired,"
            " MIN(CASE WHEN overlap_until <= ?"
            "   THEN overlap_until END)"
            "   AS oldest_expired,"
            " SUM(CASE WHEN overlap_until IS NULL"
            "   THEN 1 ELSE 0 END) AS no_expiry"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL",
            (moment.isoformat(), moment.isoformat(),
             moment.isoformat()),
        ).fetchone()
        last_run_at = None
        last_count = None
        run_started_at = None
        run_batches = 0
        run_purged = 0
        run_retries = 0
        run_progress_at = None
        last_interrupted_at = None
        last_interrupted_purged = None
        if conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'signing_overlap_purge_meta'"
        ).fetchone():
            meta = conn.execute(
                "SELECT *"
                " FROM signing_overlap_purge_meta"
                " WHERE id = 1").fetchone()
            if meta is not None:
                meta = dict(meta)
                # An empty stamp is the placeholder
                # a first in-flight run inserts
                # before any run has completed
                # (track DL), never a real time.
                last_run_at = meta.get(
                    "last_run_at") or None
                last_count = meta.get("last_count")
                if last_run_at is None:
                    last_count = None
                run_started_at = meta.get(
                    "run_started_at") or None
                run_batches = meta.get(
                    "run_batches") or 0
                run_purged = meta.get(
                    "run_purged") or 0
                run_retries = meta.get(
                    "run_retries") or 0
                run_progress_at = meta.get(
                    "run_progress_at") or None
                last_interrupted_at = meta.get(
                    "last_interrupted_at") or None
                last_interrupted_purged = meta.get(
                    "last_interrupted_purged")
    expired = row["expired"] or 0

    def _age(value):
        # Malformed or far-future stamps are a
        # degraded state, never a negative age
        # that suppresses the warning (track DJ
        # review).
        try:
            return int((moment - _signing_moment(
                value)).total_seconds())
        except (TypeError, ValueError):
            return None

    oldest_age = (_age(row["oldest_expired"])
                  if row["oldest_expired"] else None)
    last_age = _age(last_run_at) if last_run_at \
        else None
    # Interrupted is measured from the last batch
    # heartbeat, not the start (track DL review):
    # a long healthy purge keeps moving it.
    heartbeat = run_progress_at or run_started_at
    run_age = _age(heartbeat) if heartbeat else None
    degraded_time = bool(
        (row["oldest_expired"]
         and oldest_age is None)
        or (last_run_at and last_age is None)
        or (heartbeat and run_age is None)
        or (last_age is not None and last_age < -300)
        or (run_age is not None and run_age < -300)
        or (oldest_age is not None
            and oldest_age < -300))
    if oldest_age is not None:
        oldest_age = max(0, oldest_age)
    if last_age is not None:
        last_age = max(0, last_age)
    if run_age is not None:
        run_age = max(0, run_age)
    # A started run that never recorded completion
    # is interrupted once it is older than any
    # healthy purge takes (track DL); younger than
    # that it is simply in progress. A malformed
    # start stamp counts as interrupted, never as
    # healthy silence.
    interrupted = bool(run_started_at) and (
        run_age is None
        or run_age
        > SIGNING_PURGE_INTERRUPTED_SECONDS)
    in_progress = bool(run_started_at) \
        and not interrupted
    retries_exhausted = interrupted and (
        run_retries >= SIGNING_PURGE_MAX_RETRIES)
    # Stuck also when the oldest expired secret
    # already predates the last completed purge
    # (track DJ review): that run should have
    # removed it, so waiting out the 36 hours
    # would only hide a failing purge. Five
    # minutes of grace covers a secret expiring
    # while a purge batch was in flight.
    missed_by_purge = bool(expired) and (
        last_age is not None
        and oldest_age is not None
        and oldest_age > last_age + 300)
    stuck = bool(expired) and (
        last_age is None
        or last_age > SIGNING_PURGE_STUCK_SECONDS
        or missed_by_purge
        or degraded_time)
    # Heartbeat staleness is its own degraded
    # state (track DJ review): a dead scheduler
    # is visible before the first secret expires.
    heartbeat_stale = (
        degraded_time
        or (last_age is not None
            and last_age
            > SIGNING_PURGE_STUCK_SECONDS))
    return {
        "active": row["active"] or 0,
        "expired_pending": expired,
        "oldest_expired_until": row["oldest_expired"],
        "oldest_expired_age_seconds": oldest_age,
        "last_purge_at": last_run_at,
        "last_purge_count": last_count,
        "last_purge_age_seconds": last_age,
        "missed_by_purge": missed_by_purge,
        "no_expiry": row["no_expiry"] or 0,
        "degraded_time": degraded_time,
        "heartbeat_stale": heartbeat_stale,
        "stuck": stuck,
        "run_started_at": run_started_at,
        "run_batches": run_batches,
        "run_purged": run_purged,
        "run_retries": run_retries,
        "run_age_seconds": run_age,
        "in_progress": in_progress,
        "interrupted": interrupted,
        "retries_exhausted": retries_exhausted,
        "max_retries": SIGNING_PURGE_MAX_RETRIES,
        "run_progress_at": run_progress_at,
        "last_interrupted_at": last_interrupted_at,
        "last_interrupted_purged":
            last_interrupted_purged,
    }


_SIGNING_TABLE_MISSING = object()


def _signing_row(db_path, dataset_id, moment):
    """The signing row as a dict, None when no secret
    is set, or _SIGNING_TABLE_MISSING on a database
    that predates signing. Reads first; only an
    expired overlap takes the write lock to clear
    and audit itself, so normal deliveries never
    serialize on it (track DC review)."""
    with _connect(db_path) as conn:
        if not _ensure_signing_columns(conn):
            return _SIGNING_TABLE_MISSING
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                > moment.isoformat()):
            return dict(row) if row else None
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT secret_enc, fingerprint, created_at,"
            " updated_at, previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
    return dict(row) if row else None


def set_webhook_signing_secret(db_path, dataset_id, raw,
                               actor_user_id=None,
                               overlap_seconds=0,
                               now=None,
                               expected_fingerprint=
                               _SIGNING_ANY):
    """Store a generated secret encrypted. Rotation
    with an overlap window keeps the previous secret
    signing beside the new one until the window ends
    (track DC); without one, rotation replaces the
    old secret at once. A previous secret that cannot
    be decrypted under the current server secret is
    never carried into overlap, because it could not
    sign. Returns the new fingerprint."""
    if overlap_seconds not in SIGNING_OVERLAP_CHOICES:
        raise ValueError("unsupported overlap window")
    fingerprint = signing_secret_fingerprint(raw)
    moment = _signing_moment(now)
    stamp = moment.isoformat()
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT secret_enc, fingerprint"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        existed = prior is not None
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        previous_enc = None
        previous_fingerprint = None
        overlap_until = None
        overlap_unusable = False
        if existed and overlap_seconds:
            prior_raw = _decrypt_signing_secret(
                prior["secret_enc"], dataset_id)
            if prior_raw is None:
                overlap_unusable = True
            else:
                previous_enc = _encrypt_signing_secret(
                    prior_raw, dataset_id,
                    slot="previous")
                previous_fingerprint = (
                    prior["fingerprint"])
                overlap_until = (
                    moment + timedelta(
                        seconds=overlap_seconds)
                ).isoformat()
        conn.execute(
            "INSERT INTO webhook_signing_secrets"
            " (dataset_id, secret_enc, fingerprint,"
            "  created_at, updated_at,"
            "  previous_secret_enc,"
            "  previous_fingerprint, overlap_until)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(dataset_id) DO UPDATE SET"
            "  secret_enc = excluded.secret_enc,"
            "  fingerprint = excluded.fingerprint,"
            "  updated_at = excluded.updated_at,"
            "  previous_secret_enc ="
            "   excluded.previous_secret_enc,"
            "  previous_fingerprint ="
            "   excluded.previous_fingerprint,"
            "  overlap_until = excluded.overlap_until",
            (dataset_id,
             _encrypt_signing_secret(raw, dataset_id),
             fingerprint, stamp, stamp, previous_enc,
             previous_fingerprint, overlap_until),
        )
        _audit(
            conn,
            "webhook_signing_rotated" if existed
            else "webhook_signing_created",
            "Webhook signing secret "
            + ("rotated" if existed else "created"),
            actor_user_id=actor_user_id,
            dataset_id=dataset_id,
            old_fingerprint=(
                prior["fingerprint"] if prior else None),
            new_fingerprint=fingerprint,
            overlap_seconds=(
                overlap_seconds if overlap_until else 0),
            overlap_unusable=overlap_unusable,
        )
        if overlap_until:
            _audit(
                conn, "webhook_signing_overlap_started",
                "Webhook signing overlap started; the "
                "previous secret keeps signing until "
                "the window ends",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=previous_fingerprint,
                new_fingerprint=fingerprint,
                overlap_until=overlap_until,
                overlap_seconds=overlap_seconds,
            )
    return fingerprint


def get_webhook_signing_secret(db_path, dataset_id):
    """The current raw secret for signing, or None
    when unset or undecryptable under the current
    app secret."""
    secrets = get_webhook_signing_secrets(
        db_path, dataset_id)
    return secrets[0] if secrets else None


def get_webhook_signing_secrets(db_path, dataset_id,
                                now=None):
    """Raw secrets that must sign the next delivery:
    the current secret, plus the previous one while
    its overlap window runs (track DC). Empty when
    signing is off or when any active secret cannot
    be decrypted, so callers fail closed instead of
    silently signing with fewer secrets than the
    receiver was told to expect."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return []
    if row is None:
        return []
    current = _decrypt_signing_secret(
        row["secret_enc"], dataset_id)
    if current is None:
        return []
    secrets = [current]
    if (row["previous_secret_enc"]
            and row["overlap_until"]
            and row["overlap_until"] > moment.isoformat()):
        previous = _decrypt_signing_secret(
            row["previous_secret_enc"], dataset_id,
            slot="previous")
        if previous is None:
            return []
        secrets.append(previous)
    return secrets


def webhook_signing_status(db_path, dataset_id,
                           now=None):
    """Fingerprints, dates, and overlap state for
    display, never a secret. usable is False when
    an active secret cannot be decrypted under the
    current app secret."""
    moment = _signing_moment(now)
    row = _signing_row(db_path, dataset_id, moment)
    if row is _SIGNING_TABLE_MISSING:
        return None
    if row is None:
        return None
    overlap_active = bool(
        row["previous_secret_enc"]
        and row["overlap_until"]
        and row["overlap_until"] > moment.isoformat())
    usable = _decrypt_signing_secret(
        row["secret_enc"], dataset_id) is not None
    if usable and overlap_active:
        usable = _decrypt_signing_secret(
            row["previous_secret_enc"],
            dataset_id, slot="previous") is not None
    return {
        "fingerprint": row["fingerprint"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "usable": usable,
        "previous_fingerprint": (
            row["previous_fingerprint"]
            if overlap_active else None),
        "overlap_until": (
            row["overlap_until"]
            if overlap_active else None),
        "overlap_active": overlap_active,
    }


def end_webhook_signing_overlap(db_path, dataset_id,
                                actor_user_id=None,
                                now=None,
                                expected_overlap_until=
                                _SIGNING_ANY):
    """End a rotation overlap early (track DC): the
    previous secret stops signing at once. Audited
    with both fingerprints and the scheduled end.
    Returns True when an active overlap ended."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            return False
        _purge_expired_overlap(conn, dataset_id, moment)
        row = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if (row is None or not row["overlap_until"]
                or row["overlap_until"]
                <= moment.isoformat()):
            return False
        if (expected_overlap_until is not _SIGNING_ANY
                and row["overlap_until"]
                != expected_overlap_until):
            raise SigningStateChanged(
                "signing state changed")
        cur = conn.execute(
            "UPDATE webhook_signing_secrets SET"
            " previous_secret_enc = NULL,"
            " previous_fingerprint = NULL,"
            " overlap_until = NULL"
            " WHERE dataset_id = ?"
            " AND overlap_until = ?",
            (dataset_id, row["overlap_until"]))
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_overlap_ended",
                "Webhook signing overlap ended early; "
                "the previous secret stops signing",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                previous_fingerprint=(
                    row["previous_fingerprint"]),
                new_fingerprint=row["fingerprint"],
                overlap_until=row["overlap_until"],
            )
        return cur.rowcount > 0


def revoke_webhook_signing_secret(db_path, dataset_id,
                                  actor_user_id=None,
                                  expected_fingerprint=
                                  _SIGNING_ANY):
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_signing_columns(conn)
        prior = conn.execute(
            "SELECT fingerprint, previous_fingerprint,"
            " overlap_until FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        ).fetchone()
        if expected_fingerprint is not _SIGNING_ANY:
            current_fingerprint = (
                prior["fingerprint"] if prior else None)
            if current_fingerprint != expected_fingerprint:
                raise SigningStateChanged(
                    "signing state changed")
        cur = conn.execute(
            "DELETE FROM webhook_signing_secrets"
            " WHERE dataset_id = ?", (dataset_id,),
        )
        if cur.rowcount:
            _audit(
                conn, "webhook_signing_revoked",
                "Webhook signing secret revoked",
                actor_user_id=actor_user_id,
                dataset_id=dataset_id,
                old_fingerprint=(
                    prior["fingerprint"]
                    if prior else None),
                previous_fingerprint=(
                    prior["previous_fingerprint"]
                    if prior else None),
                had_overlap=bool(
                    prior and prior["overlap_until"]),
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
            now_dt = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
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
    now = now or datetime.now(timezone.utc)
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
    expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    conn.execute(
        "INSERT INTO ingest_idempotency"
        " (user_id, dataset_id, request_key, run_id, response_json, expires_at, payload_hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*scope, run_id, json.dumps(response), expires, payload_hash),
    )


def purge_run_sources(
    db_path, user_id, *, now=None, max_bytes=MAX_RUN_SOURCE_BYTES_PER_ACCOUNT
):
    now = now or datetime.now(timezone.utc)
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
    today = today or datetime.now(timezone.utc).date()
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
        (datetime.now(timezone.utc).date().isoformat(),),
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
        datetime.now(timezone.utc) - timedelta(days=WEBHOOK_LOG_MAX_AGE_DAYS)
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
    today = datetime.now(timezone.utc).date()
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
    now = now or datetime.now(timezone.utc)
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
    now = now or datetime.now(timezone.utc)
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
    now = now or datetime.now(timezone.utc)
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
