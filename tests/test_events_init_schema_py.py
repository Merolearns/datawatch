"""Track PY pins: init_schema lives in events_init_schema, re-exported by events."""

import inspect
import pickle
import sqlite3
import subprocess
import sys

import events
import events_init_schema


def test_reexport_identity():
    assert events.init_schema is events_init_schema.init_schema


def test_signature_unchanged():
    assert str(inspect.signature(events_init_schema.init_schema)) == "(conn)"


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys; import events_init_schema;"
        " assert 'events' not in sys.modules, [m for m in sys.modules if m == 'events'];"
        " print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(events_init_schema.init_schema)
    assert b"events_init_schema" in blob
    assert pickle.loads(blob) is events_init_schema.init_schema


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cevents\ninit_schema\n."
    assert pickle.loads(blob) is events_init_schema.init_schema


def _seeded_conn(tmp_path):
    path = str(tmp_path / "measure.db")
    conn = events.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);
        CREATE TABLE datasets (
          id INTEGER PRIMARY KEY, user_id INTEGER, created_at TEXT);
        CREATE TABLE runs (
          id INTEGER PRIMARY KEY, dataset_id INTEGER, created_at TEXT,
          source TEXT);
        INSERT INTO users (id, username) VALUES (1, 'pilot-person');
        INSERT INTO datasets (id, user_id, created_at)
          VALUES (10, 1, '2026-01-01T00:00:00+00:00');
        INSERT INTO runs (dataset_id, created_at, source) VALUES
          (10, '2026-01-02T10:00:00+00:00', 'manual'),
          (10, '2026-01-03T10:00:00+00:00', 'api'),
          (10, '2026-01-05T10:00:00+00:00', 'manual'),
          (10, '2026-01-05T11:00:00+00:00', 'manual');
        """
    )
    return conn


def test_round_trip_creates_measurement_tables(tmp_path):
    conn = _seeded_conn(tmp_path)
    events.init_schema(conn)
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "measurement_events" in tables
    assert "pilot_records" in tables
    assert "measurement_weekly_aggregates" in tables
    assert "measurement_weekly_decisions" in tables
    user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    assert "measurement_source" in user_cols
    assert "measurement_contract_count" in user_cols
    indexes = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert "measurement_time_type" in indexes
    assert "measurement_link" in indexes
    conn.close()


def test_round_trip_backfills_legacy_counters(tmp_path):
    conn = _seeded_conn(tmp_path)
    events.init_schema(conn)
    row = conn.execute(
        "SELECT measurement_contract_count, measurement_first_contract_at"
        " FROM users WHERE id=1"
    ).fetchone()
    assert row[0] == 1
    assert row[1] == "2026-01-01T00:00:00+00:00"
    d = conn.execute(
        "SELECT measurement_delivery_count, measurement_first_delivery_day,"
        " measurement_last_delivery_day, measurement_repeat_3"
        " FROM datasets WHERE id=10"
    ).fetchone()
    assert tuple(d) == (3, "2026-01-02", "2026-01-05", 1)
    conn.close()


def test_init_schema_idempotent(tmp_path):
    conn = _seeded_conn(tmp_path)
    events.init_schema(conn)
    events.init_schema(conn)
    d = conn.execute(
        "SELECT measurement_delivery_count FROM datasets WHERE id=10"
    ).fetchone()
    assert d[0] == 3
    conn.close()


def test_init_schema_on_plain_sqlite_connection(tmp_path):
    path = str(tmp_path / "plain.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY);"
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER,"
        " created_at TEXT);"
    )
    events_init_schema.init_schema(conn)
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "measurement_events" in tables
    conn.close()
