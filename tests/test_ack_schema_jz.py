"""Track JZ: acknowledgement schema in ack_schema."""

import sqlite3
import subprocess
import sys
from pathlib import Path

import ack_schema
import acks
import store
import store_init


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_identity_across_modules():
    leaf = ack_schema._init_warning_acknowledgements
    assert acks._init_warning_acknowledgements is leaf
    assert store._init_warning_acknowledgements is leaf
    assert store_init._init_warning_acknowledgements is leaf
    assert ack_schema._parse_cadence_basis is acks._parse_cadence_basis
    assert ack_schema._utc_now is acks._utc_now
    assert (
        ack_schema._record_snapshot_history
        is acks._record_snapshot_history
    )


def test_leaf_imports_without_resident():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_schema; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "assert 'store_init' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True,
    )


def test_schema_round_trip_idempotent():
    conn = _conn()
    ack_schema._init_warning_acknowledgements(conn)
    ack_schema._init_warning_acknowledgements(conn)
    assert {
        "warning_acknowledgements",
        "ack_matched_history",
        "ack_snapshot_history",
        "ack_refill_slots",
    } <= _tables(conn)
    columns = _columns(conn, "warning_acknowledgements")
    assert {
        "observed_count", "ceiling", "group_value",
        "deviation_bound", "deviation_bounds_by_group",
        "materiality_percent", "backfilled_at",
        "backfill_provisional_until", "review_deadline_at",
        "review_snooze_reason", "provisional_basis",
        "review_basis", "last_refill_at",
    } <= columns
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at)"
        " VALUES (1, 'channel', 'allowed', 'group',"
        " '2026-12-17T00:00:00+00:00')"
    )
    ack_schema._init_warning_acknowledgements(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM warning_acknowledgements"
    ).fetchone()[0] == 1


def test_legacy_upgrade_genesis_and_refill_seed():
    conn = _conn()
    conn.executescript(
        """
        CREATE TABLE warning_acknowledgements (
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
        """
    )
    ack_schema._init_warning_acknowledgements(conn)
    basis = (
        '{"interval_days": 7, "basis": "schedule",'
        ' "window_days": 21, "set_at": "2026-12-01T00:00:00+00:00"}'
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at,"
        "  provisional_basis, last_refill_at)"
        " VALUES (1, 'channel', 'allowed', 'group',"
        " '2026-12-01T00:00:00+00:00', ?,"
        " '2026-12-05T00:00:00+00:00')",
        (basis,),
    )
    ack_schema._init_warning_acknowledgements(conn)
    ack_schema._init_warning_acknowledgements(conn)
    genesis = conn.execute(
        "SELECT kind, event FROM ack_snapshot_history"
    ).fetchall()
    assert [(row[0], row[1]) for row in genesis] == [
        ("provisional", "provisional_recorded")
    ]
    slots = conn.execute(
        "SELECT dataset_id, column_name, rule, queue_time"
        " FROM ack_refill_slots"
    ).fetchall()
    assert [tuple(row) for row in slots] == [
        (1, "channel", "allowed", "2026-12-05T00:00:00+00:00")
    ]
