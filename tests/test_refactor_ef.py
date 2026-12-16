"""Track EF pins: one shared SQLite connection factory.

Before the refactor ten call sites opened connections directly and
the pilot/support connection had no busy timeout and no foreign-key
enforcement. These pins prove every application connection now
carries the standard per-connection settings, row types are
preserved per caller, and no application module opens sqlite3
directly anymore.
"""

import pathlib
import sqlite3

import dbconn
import events
import pilot
import store

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_MODULES = [
    "app.py", "auth.py", "checker.py", "digest.py", "edge.py",
    "engine.py", "events.py", "mailer.py", "monitor.py", "pilot.py",
    "recurring.py", "store.py", "trust.py",
]


def _pragmas(conn):
    return {
        "busy_timeout": conn.execute(
            "PRAGMA busy_timeout").fetchone()[0],
        "foreign_keys": conn.execute(
            "PRAGMA foreign_keys").fetchone()[0],
        "synchronous": conn.execute(
            "PRAGMA synchronous").fetchone()[0],
    }


def test_factory_applies_standard_pragmas(tmp_path):
    conn = dbconn.connect(str(tmp_path / "a.db"))
    try:
        assert _pragmas(conn) == {
            "busy_timeout": 5000, "foreign_keys": 1, "synchronous": 1}
        conn.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        conn.execute("INSERT INTO t VALUES (1, 'x')")
        row = conn.execute("SELECT id, name FROM t").fetchone()
        assert isinstance(row, sqlite3.Row)
        assert row["name"] == "x"
    finally:
        conn.close()


def test_factory_tuple_rows_preserved(tmp_path):
    conn = dbconn.connect(str(tmp_path / "b.db"), rows=False)
    try:
        assert _pragmas(conn)["busy_timeout"] == 5000
        conn.execute("CREATE TABLE t (pool TEXT, attempts INTEGER)")
        conn.execute("INSERT INTO t VALUES ('total', 3)")
        rows = conn.execute("SELECT pool, attempts FROM t").fetchall()
        assert dict(rows) == {"total": 3}
    finally:
        conn.close()


def test_store_events_pilot_connections_all_guarded(tmp_path):
    db = str(tmp_path / "c.db")
    store.init_db(db)
    for opener in (store._connect, events.connect, pilot._connect):
        conn = opener(db)
        try:
            assert _pragmas(conn) == {
                "busy_timeout": 5000, "foreign_keys": 1,
                "synchronous": 1}, opener
        finally:
            conn.close()


def test_pilot_connection_enforces_foreign_keys(tmp_path):
    db = str(tmp_path / "d.db")
    store.init_db(db)
    conn = pilot._connect(db)
    try:
        conn.execute(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE child (id INTEGER PRIMARY KEY, "
            "parent_id INTEGER REFERENCES parent(id))")
        try:
            conn.execute(
                "INSERT INTO child (id, parent_id) VALUES (1, 999)")
            raised = False
        except sqlite3.IntegrityError:
            raised = True
        assert raised
    finally:
        conn.close()


def test_no_application_module_opens_sqlite_directly():
    for name in APP_MODULES:
        text = (ROOT / name).read_text()
        assert "sqlite3.connect" not in text, name
    assert "sqlite3.connect" in (ROOT / "dbconn.py").read_text()
