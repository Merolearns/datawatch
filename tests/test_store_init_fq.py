"""Track FQ pins: database initialization and migrations in a leaf.

The initialization and migration helpers moved verbatim from
store.py into store_init.py. store re-exports every moved name
identically, so callers are unchanged. store_init is canonical
for patching internal calls.
"""

import sqlite3
import subprocess
import sys
from pathlib import Path

import store
import store_init

MOVED_NAMES = [
    "init_db",
    "log",
    "_migrate_trust",
    "_normalize_existing_usernames",
    "_add_column_if_missing",
    "_init_recurring",
    "SOURCE_HEADER_NAMES",
    "SOURCE_HEADER_VALUE_MAX",
    "_init_fetch_auth",
]


def _tables(db):
    with store._connect(db) as conn:
        return {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }


def _columns(db, table):
    with store._connect(db) as conn:
        return {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table})")
        }


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 9
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(store_init, name), name
    assert store.SOURCE_HEADER_NAMES == ("Authorization", "X-API-Key")
    assert store.SOURCE_HEADER_VALUE_MAX == 4096
    assert store.log.name == "store"
    assert store._connect is store_init._connect


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import store_init; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_fresh_init_is_complete_and_idempotent(tmp_path):
    db = str(tmp_path / "fq.db")
    store.init_db(db)
    store.init_db(db)

    assert {
        "users", "datasets", "runs", "api_keys", "share_links",
        "dataset_settings", "audit_log", "contract_versions",
    } <= _tables(db)
    assert {"session_epoch", "email", "timezone"} <= _columns(db, "users")
    assert {"workspace_id", "archived_at"} <= _columns(db, "datasets")
    assert {"content_hash", "source_csv_text"} <= _columns(db, "runs")
    assert "source_header_host" in _columns(db, "dataset_settings")

    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "order_id", "type": "integer", "required": True},
        ]},
    )
    assert store.get_dataset(db, dataset_id)["name"] == "orders"


def test_legacy_database_migration_round_trip(tmp_path):
    db = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db)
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
            CREATE TABLE dataset_settings (
                dataset_id INTEGER PRIMARY KEY,
                source_url TEXT,
                webhook_url TEXT,
                freshness_time TEXT,
                freshness_utc_offset_minutes INTEGER,
                row_count_change_pct REAL,
                updated_at TEXT NOT NULL,
                source_header_value TEXT
            );
            INSERT INTO users VALUES
                (1, 'Alice', 'hash', '2026-01-01T00:00:00+00:00'),
                (2, 'ALICE', 'hash', '2026-01-02T00:00:00+00:00'),
                (3, 'Bob', 'hash', '2026-01-03T00:00:00+00:00');
            INSERT INTO datasets VALUES (
                10, 3, 'orders',
                '{"name": "orders", "columns": []}',
                '2026-01-03T00:00:00+00:00'
            );
            INSERT INTO runs VALUES (
                20, 10, 'orders.csv', 100.0, 0, 0, 1, 1, '{}',
                '2026-01-03T00:00:00+00:00'
            );
            INSERT INTO dataset_settings VALUES (
                10, 'https://example.com/feed.csv', NULL, NULL, NULL,
                NULL, '2026-01-03T00:00:00+00:00', 'saved-value'
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    store.init_db(db)
    store.init_db(db)

    with store._connect(db) as conn:
        usernames = [
            row["username"]
            for row in conn.execute("SELECT username FROM users ORDER BY id")
        ]
        dataset = conn.execute(
            "SELECT workspace_id, current_contract_version_id"
            " FROM datasets WHERE id = 10"
        ).fetchone()
        run = conn.execute(
            "SELECT contract_version_id FROM runs WHERE id = 20"
        ).fetchone()
        settings = conn.execute(
            "SELECT source_header_host FROM dataset_settings"
            " WHERE dataset_id = 10"
        ).fetchone()
        versions = conn.execute(
            "SELECT COUNT(*) AS n FROM contract_versions"
            " WHERE dataset_id = 10"
        ).fetchone()["n"]

    assert usernames == ["alice", "alice~2", "bob"]
    assert dataset["workspace_id"] is not None
    assert dataset["current_contract_version_id"] is not None
    assert run["contract_version_id"] == dataset[
        "current_contract_version_id"
    ]
    assert settings["source_header_host"] == "example.com"
    assert versions == 1
