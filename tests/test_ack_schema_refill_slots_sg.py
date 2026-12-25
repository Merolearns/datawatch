"""Track SG: refill slot schema in ack_schema_refill_slots."""

import pickle
import subprocess
import sys
from pathlib import Path

import ack_schema
import ack_schema_refill_slots
import dbconn

ROOT = Path(__file__).resolve().parent.parent
LEAF = ack_schema_refill_slots._init_ack_refill_slots


def _conn(tmp_path):
    return dbconn.connect(str(tmp_path / "sg.db"))


def _insert_ack(conn, dataset_id, column, rule, stamp):
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at,"
        " last_refill_at) VALUES (?, ?, ?, 'rule',"
        " '2026-01-01T00:00:00', ?)",
        (dataset_id, column, rule, stamp),
    )
    conn.commit()


def _slot(conn, dataset_id=1, column="amount", rule="sum_equals"):
    return conn.execute(
        "SELECT queue_time, updated_at FROM ack_refill_slots"
        " WHERE dataset_id = ? AND column_name = ? AND rule = ?",
        (dataset_id, column, rule),
    ).fetchone()


def test_reexport_identity():
    assert ack_schema._init_ack_refill_slots is LEAF


def test_module_home():
    assert LEAF.__module__ == "ack_schema_refill_slots"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import ack_schema_refill_slots; "
        "assert 'ack_schema' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), check=True
    )


def test_pickle_by_leaf_path():
    blob = pickle.dumps(LEAF, protocol=2)
    assert pickle.loads(blob) is LEAF


def test_old_path_pickle_resolves_through_reexport():
    original = LEAF.__module__
    try:
        LEAF.__module__ = "ack_schema"
        blob = pickle.dumps(LEAF, protocol=2)
    finally:
        LEAF.__module__ = original
    assert pickle.loads(blob) is LEAF


def test_creates_table_with_exact_columns(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    info = conn.execute(
        "PRAGMA table_info(ack_refill_slots)"
    ).fetchall()
    assert [row["name"] for row in info] == [
        "dataset_id", "column_name", "rule", "queue_time",
        "updated_at",
    ]
    assert [row["pk"] for row in info] == [1, 2, 3, 0, 0]


def test_seed_round_trip_takes_max_stamp(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-02-01T10:00:00")
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-03-01T10:00:00")
    _insert_ack(conn, 1, "amount", "sum_equals", None)
    LEAF(conn)
    row = _slot(conn)
    assert row["queue_time"] == "2026-03-01T10:00:00"
    assert row["updated_at"] == "2026-03-01T10:00:00"


def test_seed_ignores_unstamped_acknowledgements(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    _insert_ack(conn, 1, "amount", "sum_equals", None)
    LEAF(conn)
    assert _slot(conn) is None


def test_seed_is_monotonic_on_rerun(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-03-01T10:00:00")
    LEAF(conn)
    conn.execute(
        "UPDATE warning_acknowledgements"
        " SET last_refill_at = '2026-01-01T10:00:00'"
    )
    conn.commit()
    LEAF(conn)
    assert _slot(conn)["queue_time"] == "2026-03-01T10:00:00"


def test_seed_advances_with_newer_stamp(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-03-01T10:00:00")
    LEAF(conn)
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-04-01T10:00:00")
    LEAF(conn)
    assert _slot(conn)["queue_time"] == "2026-04-01T10:00:00"


def test_double_init_idempotent(tmp_path):
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    _insert_ack(conn, 1, "amount", "sum_equals",
                "2026-03-01T10:00:00")
    ack_schema._init_warning_acknowledgements(conn)
    ack_schema._init_warning_acknowledgements(conn)
    rows = conn.execute(
        "SELECT COUNT(*) AS n FROM ack_refill_slots"
    ).fetchone()
    assert rows["n"] == 1
    assert _slot(conn)["queue_time"] == "2026-03-01T10:00:00"


def test_patch_resident_name_governs_init(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        ack_schema, "_init_ack_refill_slots", calls.append
    )
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    assert calls == [conn]


def test_patch_leaf_name_does_not_govern_init(tmp_path, monkeypatch):
    def boom(conn):
        raise AssertionError("leaf patch must not govern")

    monkeypatch.setattr(
        ack_schema_refill_slots, "_init_ack_refill_slots", boom
    )
    conn = _conn(tmp_path)
    ack_schema._init_warning_acknowledgements(conn)
    info = conn.execute(
        "PRAGMA table_info(ack_refill_slots)"
    ).fetchall()
    assert len(info) == 5
