"""Track NY pins: the sighting and re-auth failure schema
helper lives in reauth_sighting_schema, and every existing
path (reauth_limiter, reauth, store, previous_secret and its
sibling leaves) resolves to that one identical function."""

import pickle
import sqlite3
import subprocess
import sys
import time

import previous_secret
import reauth
import reauth_limiter
import reauth_sighting_schema
import store

HELPER = reauth_sighting_schema._ensure_sighting_tables

EXPECTED_TABLES = {
    "previous_secret_sightings",
    "previous_secret_alerts",
    "previous_secret_alert_snoozes",
    "previous_secret_since_corrections",
    "ops_reauth_failures",
}

EXPECTED_FAILURE_COLUMNS = {
    "user_id", "failed_at", "ip_key", "reserved",
    "admin_cleared", "cycle", "admin_only",
    "reserved_since", "pool",
}


def _columns(conn, table):
    return [row[1] for row in conn.execute(
        "PRAGMA table_info(%s)" % table)]


def _tables(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table'")}


def test_identity_across_the_chain():
    assert reauth_limiter._ensure_sighting_tables is HELPER
    assert reauth._ensure_sighting_tables is HELPER
    assert store._ensure_sighting_tables is HELPER
    assert previous_secret._ensure_sighting_tables is HELPER


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import reauth_sighting_schema\n"
        "assert 'reauth_limiter' not in sys.modules\n"
        "assert 'reauth' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "assert 'previous_secret' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_schema_round_trip_is_idempotent():
    conn = sqlite3.connect(":memory:")
    HELPER(conn)
    first = _tables(conn)
    HELPER(conn)
    assert _tables(conn) == first
    assert EXPECTED_TABLES <= first
    assert "last_seen" in _columns(
        conn, "previous_secret_sightings")
    assert "sent" in _columns(conn, "previous_secret_alerts")
    assert EXPECTED_FAILURE_COLUMNS <= set(_columns(
        conn, "ops_reauth_failures"))
    indexes = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'index'")}
    assert "ops_reauth_failures_user_time" in indexes
    assert "ops_reauth_failures_ip_time" in indexes
    conn.close()


def test_legacy_tables_migrate_in_place():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE previous_secret_sightings ("
        "secret_hash TEXT PRIMARY KEY, key_id TEXT, "
        "first_seen TEXT NOT NULL)")
    conn.execute(
        "INSERT INTO previous_secret_sightings "
        "VALUES ('hash1', 'key-1', '2026-01-01')")
    conn.execute(
        "CREATE TABLE previous_secret_alerts ("
        "secret_hash TEXT NOT NULL, "
        "alert_date TEXT NOT NULL, "
        "PRIMARY KEY (secret_hash, alert_date))")
    conn.execute(
        "INSERT INTO previous_secret_alerts "
        "VALUES ('hash1', '2026-01-02')")
    conn.execute(
        "CREATE TABLE ops_reauth_failures ("
        "user_id INTEGER NOT NULL, "
        "failed_at REAL NOT NULL)")
    conn.execute(
        "INSERT INTO ops_reauth_failures VALUES (7, 1.5)")
    HELPER(conn)
    assert "last_seen" in _columns(
        conn, "previous_secret_sightings")
    row = conn.execute(
        "SELECT first_seen, last_seen FROM "
        "previous_secret_sightings").fetchone()
    assert row == ("2026-01-01", "")
    # Pre-split alert claims count as sent.
    assert conn.execute(
        "SELECT sent FROM previous_secret_alerts"
    ).fetchone()[0] == 1
    assert EXPECTED_FAILURE_COLUMNS <= set(_columns(
        conn, "ops_reauth_failures"))
    assert conn.execute(
        "SELECT user_id, pool FROM ops_reauth_failures"
    ).fetchone() == (7, "ops")
    conn.close()


def test_limiter_round_trip_through_leaf_schema(tmp_path):
    db_path = str(tmp_path / "reauth.db")
    count, unlock = reauth_limiter.ops_reauth_failures_in_window(
        db_path, 42)
    assert (count, unlock) == (0, "")
    assert not reauth_limiter.ops_reauth_locked(db_path, 42)
    stamp = time.time()
    conn = sqlite3.connect(db_path)
    for _ in range(5):
        conn.execute(
            "INSERT INTO ops_reauth_failures "
            "(user_id, failed_at) VALUES (42, ?)", (stamp,))
    conn.commit()
    conn.close()
    count, unlock = reauth_limiter.ops_reauth_failures_in_window(
        db_path, 42)
    assert count == 5
    assert unlock
    assert reauth_limiter.ops_reauth_locked(db_path, 42)
    assert not reauth_limiter.ops_reauth_locked(db_path, 43)


def test_pickle_by_leaf_path_and_old_path():
    assert HELPER.__module__ == "reauth_sighting_schema"
    assert pickle.loads(pickle.dumps(HELPER)) is HELPER
    old = pickle.loads(
        b"creauth_limiter\n_ensure_sighting_tables\n.")
    assert old is HELPER
