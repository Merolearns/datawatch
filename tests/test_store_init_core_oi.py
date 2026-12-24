"""Track OI: core table creation extracted from store_init.

The executescript block that creates the thirteen core tables
moved verbatim from store_init.init_db into
store_init_core._init_core_schema. store_init re-exports the name
identically, so the store chain and every caller are unchanged.
store_init_core is canonical for patching internal calls.
"""

import pickle
import sqlite3
import subprocess
import sys

import store
import store_init
import store_init_core

CORE_TABLES = {
    "users",
    "datasets",
    "runs",
    "violations",
    "schedules",
    "alert_rules",
    "alerts",
    "support_messages",
    "support_replies",
    "support_notes",
    "support_events",
    "support_drafts",
    "pending_contracts",
}


def _tables(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def test_identity_across_chain():
    assert store_init._init_core_schema is store_init_core._init_core_schema
    assert store.init_db is store_init.init_db
    assert store_init_core._init_core_schema.__module__ == "store_init_core"


def test_leaf_imports_without_store_init_or_store():
    code = (
        "import sys; import store_init_core; "
        "assert 'store_init' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path_resolves():
    payload = pickle.dumps(store_init_core._init_core_schema)
    assert b"store_init_core" in payload
    assert pickle.loads(payload) is store_init_core._init_core_schema
    legacy = b"cstore_init\n_init_core_schema\n."
    assert pickle.loads(legacy) is store_init_core._init_core_schema


def test_leaf_creates_exactly_the_core_tables(tmp_path):
    db = str(tmp_path / "core.db")
    conn = sqlite3.connect(db)
    try:
        store_init_core._init_core_schema(conn)
        # sqlite_sequence is sqlite's own bookkeeping table for the
        # AUTOINCREMENT support_drafts table, not a core table.
        assert _tables(conn) - {"sqlite_sequence"} == CORE_TABLES
        cols = {
            row[1] for row in conn.execute("PRAGMA table_info(users)")
        }
        assert cols == {"id", "username", "password_hash", "created_at"}
        # Idempotent: a second run adds nothing and drops nothing.
        store_init_core._init_core_schema(conn)
        assert _tables(conn) - {"sqlite_sequence"} == CORE_TABLES
    finally:
        conn.close()


def test_fresh_database_init_round_trip(tmp_path):
    db = str(tmp_path / "fresh.db")
    store_init.init_db(db)
    conn = sqlite3.connect(db)
    try:
        tables = _tables(conn)
        assert CORE_TABLES <= tables
        # A migrated column proves the rest of init_db still ran.
        run_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(runs)")
        }
        assert "profile_json" in run_cols
        assert "content_hash" in run_cols
    finally:
        conn.close()
    # Re-running init on an existing database is a no-op convergence.
    store_init.init_db(db)
    conn = sqlite3.connect(db)
    try:
        assert CORE_TABLES <= _tables(conn)
    finally:
        conn.close()


def test_init_db_patched_leaf_intercepts(tmp_path, monkeypatch):
    calls = []
    real = store_init_core._init_core_schema

    def spy(conn):
        calls.append(1)
        return real(conn)

    monkeypatch.setattr(store_init, "_init_core_schema", spy)
    db = str(tmp_path / "spy.db")
    store_init.init_db(db)
    assert calls == [1]
    conn = sqlite3.connect(db)
    try:
        assert CORE_TABLES <= _tables(conn)
    finally:
        conn.close()
