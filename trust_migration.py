"""Trust migration: workspaces, contract versions, audit log (track JD).

Extracted verbatim from store_init.py; store_init and store
re-export _migrate_trust identically so existing callers are
unchanged. Patch trust_migration for internal calls.
"""

import datasets as _datasets_module
import dbconn
import timeutil

_add_column_if_missing = dbconn.add_column_if_missing
_personal_workspace_id = _datasets_module._personal_workspace_id
_utc_now = timeutil.utc_now_iso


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
