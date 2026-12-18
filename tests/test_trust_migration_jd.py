"""Track JD: trust migration extracted from store_init.

trust_migration owns the workspaces, contract versions, audit
log, and retention migration. store_init and store re-export
_migrate_trust identically, so callers are unchanged. Patch
trust_migration for internal calls.
"""

import sqlite3
import subprocess
import sys

import datasets
import dbconn
import store
import store_init
import timeutil
import trust_migration


def test_moved_name_identical_across_modules():
    assert trust_migration._migrate_trust is store_init._migrate_trust
    assert trust_migration._migrate_trust is store._migrate_trust
    assert (
        trust_migration._add_column_if_missing
        is dbconn.add_column_if_missing
    )
    assert (
        trust_migration._personal_workspace_id
        is datasets._personal_workspace_id
    )
    assert trust_migration._utc_now is timeutil.utc_now_iso


def test_leaf_imports_without_store_init_or_store():
    code = (
        "import sys; import trust_migration; "
        "assert 'store_init' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _legacy_db(path):
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE datasets (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                contract_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE runs (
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
            CREATE TABLE violations (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL,
                row_no INTEGER,
                column_name TEXT,
                rule TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                value TEXT
            );
            CREATE TABLE schedules (
                id INTEGER PRIMARY KEY,
                dataset_id INTEGER UNIQUE NOT NULL,
                interval_minutes INTEGER NOT NULL DEFAULT 60,
                enabled INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                next_run_at TEXT
            );
            CREATE TABLE alerts (
                id INTEGER PRIMARY KEY,
                dataset_id INTEGER NOT NULL,
                run_id INTEGER,
                rule TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                acknowledged INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO users VALUES
                (1, 'owner', 'hash', '2026-01-01T00:00:00+00:00'),
                (2, 'newcomer', 'hash', '2026-01-02T00:00:00+00:00');
            INSERT INTO datasets VALUES (
                10, 1, 'orders',
                '{"name": "orders", "columns": []}',
                '2026-01-01T00:00:00+00:00'
            );
            INSERT INTO runs VALUES (
                20, 10, 'orders.csv', 100.0, 0, 0, 1, 1, '{}',
                '2026-01-01T00:00:00+00:00'
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def test_migrate_trust_legacy_round_trip(tmp_path):
    db = str(tmp_path / "jd.db")
    _legacy_db(db)
    with dbconn.connect(db) as conn:
        trust_migration._migrate_trust(conn)
        trust_migration._migrate_trust(conn)
        counts = {
            table: conn.execute(
                f"SELECT COUNT(*) AS n FROM {table}"
            ).fetchone()["n"]
            for table in (
                "workspaces", "workspace_members", "contract_versions",
            )
        }
        dataset = conn.execute(
            "SELECT workspace_id, current_contract_version_id"
            " FROM datasets WHERE id = 10"
        ).fetchone()
        run = conn.execute(
            "SELECT contract_version_id FROM runs WHERE id = 20"
        ).fetchone()
        users = conn.execute(
            "SELECT guard_notice_pending, session_epoch"
            " FROM users ORDER BY id"
        ).fetchall()
    assert counts == {
        "workspaces": 2,
        "workspace_members": 2,
        "contract_versions": 1,
    }
    assert dataset["workspace_id"] is not None
    assert dataset["current_contract_version_id"] is not None
    assert run["contract_version_id"] == dataset[
        "current_contract_version_id"
    ]
    assert [row["guard_notice_pending"] for row in users] == [1, 0]
    assert all(row["session_epoch"] for row in users)


def test_fresh_init_trust_tables_round_trip(tmp_path):
    db = str(tmp_path / "jd-fresh.db")
    store.init_db(db)
    store.init_db(db)
    with dbconn.connect(db) as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
    assert {
        "workspaces", "workspace_members",
        "contract_versions", "audit_log",
    } <= tables
    assert {
        "idx_contract_versions_dataset", "idx_audit_actor",
        "idx_datasets_workspace",
    } <= indexes
