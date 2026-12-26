"""Track TS pins: the allocation/refill binding group of the
acks facade lives in ack_allocation_exports.py.

The leaf only binds the identical objects from ack_allocation
(the canonical module for the two cap setters, and the
re-export point for the ack_refill and ack_matched_counts
names). acks binds the six names from the leaf and store
keeps binding them from acks, so identity must hold at every
hop and behavior through every namespace must be unchanged.
"""

import os
import pickle
import sqlite3
import subprocess
import sys

import ack_allocation
import ack_allocation_exports
import ack_matched_counts
import ack_refill
import acks
import store

NAMES = [
    "set_ack_aggregate_cap",
    "ack_refill_slot_times",
    "ack_refill_queue",
    "expire_orphan_refill_slots",
    "record_ack_matched_counts",
    "set_ack_aggregate_deviation_cap",
]


def test_leaf_binds_ack_allocation_objects():
    for name in NAMES:
        assert getattr(ack_allocation_exports, name) is getattr(
            ack_allocation, name
        )


def test_identity_chain_leaf_acks_store():
    for name in NAMES:
        leaf_obj = getattr(ack_allocation_exports, name)
        assert getattr(acks, name) is leaf_obj
        assert getattr(store, name) is leaf_obj


def test_refill_names_are_canonical_objects():
    for name in (
        "ack_refill_slot_times",
        "ack_refill_queue",
        "expire_orphan_refill_slots",
    ):
        assert getattr(ack_allocation_exports, name) is getattr(
            ack_refill, name
        )
    assert (
        ack_allocation_exports.record_ack_matched_counts
        is ack_matched_counts.record_ack_matched_counts
    )


def test_canonical_module_homes():
    assert (
        ack_allocation_exports.set_ack_aggregate_cap.__module__
        == "ack_allocation"
    )
    assert (
        ack_allocation_exports.set_ack_aggregate_deviation_cap.__module__
        == "ack_allocation"
    )
    assert ack_allocation_exports.ack_refill_queue.__module__ == "ack_refill"
    assert (
        ack_allocation_exports.record_ack_matched_counts.__module__
        == "ack_matched_counts"
    )


def test_leaf_import_loads_neither_acks_nor_store():
    code = (
        "import sys\n"
        "import ack_allocation_exports\n"
        "assert 'acks' not in sys.modules, 'acks loaded'\n"
        "assert 'store' not in sys.modules, 'store loaded'\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_canonical_path():
    blob = pickle.dumps(ack_allocation.set_ack_aggregate_cap, protocol=2)
    assert pickle.loads(blob) is ack_allocation_exports.set_ack_aggregate_cap


def test_pickle_by_leaf_path():
    fn = ack_allocation_exports.set_ack_aggregate_cap
    original = fn.__module__
    try:
        fn.__module__ = "ack_allocation_exports"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def test_pickle_by_acks_path():
    fn = acks.ack_refill_queue
    original = fn.__module__
    try:
        fn.__module__ = "acks"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is ack_allocation_exports.ack_refill_queue


def _seed_db(tmp_path):
    db_path = str(tmp_path / "ts.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER,"
        " name TEXT, contract_json TEXT, workspace_id INTEGER,"
        " current_contract_version_id INTEGER, pattern_blocked INTEGER,"
        " ack_aggregate_cap INTEGER, ack_aggregate_deviation_cap TEXT,"
        " archived_at TEXT)"
    )
    conn.execute(
        "INSERT INTO datasets VALUES"
        " (1, 7, 'D', '{}', 9, NULL, 0, NULL, NULL, NULL)"
    )
    conn.execute(
        "CREATE TABLE ack_refill_slots (dataset_id INTEGER,"
        " column_name TEXT, rule TEXT, queue_time TEXT, updated_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE warning_acknowledgements (id INTEGER PRIMARY KEY,"
        " dataset_id INTEGER, column_name TEXT, rule TEXT)"
    )
    conn.execute(
        "CREATE TABLE audit_log (id INTEGER PRIMARY KEY,"
        " actor_user_id INTEGER, workspace_id INTEGER, dataset_id INTEGER,"
        " event_type TEXT NOT NULL, summary TEXT NOT NULL,"
        " metadata_json TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()
    return db_path


def _read_cap(db_path, column):
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        f"SELECT {column} FROM datasets WHERE id = 1"
    ).fetchone()
    conn.close()
    return row[0]


def test_aggregate_cap_round_trip_through_store(tmp_path):
    db_path = _seed_db(tmp_path)
    assert store.set_ack_aggregate_cap(db_path, 1, 7, 5) == (True, None)
    assert _read_cap(db_path, "ack_aggregate_cap") == 5
    assert store.set_ack_aggregate_cap(db_path, 1, 7, None) == (True, None)
    assert _read_cap(db_path, "ack_aggregate_cap") is None


def test_aggregate_cap_refusals_exact(tmp_path):
    db_path = _seed_db(tmp_path)
    ok, error = store.set_ack_aggregate_cap(db_path, 1, 7, 0)
    assert ok is False
    assert error == (
        "The dataset acknowledgement cap must be a whole "
        "number between 1 and 100,000,000, or "
        "blank for the derived default."
    )
    assert store.set_ack_aggregate_cap(db_path, 1, 8, 5) == (
        False,
        "Dataset not found.",
    )


def test_deviation_cap_round_trip_through_acks(tmp_path):
    db_path = _seed_db(tmp_path)
    assert acks.set_ack_aggregate_deviation_cap(db_path, 1, 7, "2.5") == (
        True,
        None,
    )
    assert _read_cap(db_path, "ack_aggregate_deviation_cap") == "2.5"
    ok, error = acks.set_ack_aggregate_deviation_cap(db_path, 1, 7, "0")
    assert ok is False
    assert error == (
        "The dataset aggregate deviation cap must be "
        "a number above 0 and at most "
        "1000000000000000, "
        "or blank for the derived default."
    )


def test_refill_queue_round_trip():
    result = ack_allocation_exports.ack_refill_queue(
        [
            {"id": 3, "column_name": "email", "rule": "required",
             "active": True, "created_at": "2026-01-02T00:00:00",
             "last_refill_at": None},
            {"id": 1, "column_name": "email", "rule": "required",
             "active": True, "created_at": "2026-01-01T00:00:00",
             "last_refill_at": "2026-01-03T00:00:00"},
            {"id": 2, "column_name": None, "rule": "unique",
             "active": False, "created_at": "2026-01-01T00:00:00",
             "last_refill_at": None},
        ]
    )
    assert result == [
        {"column_name": "email", "rule": "required",
         "queue_time": "2026-01-03T00:00:00", "credited": True,
         "member_ids": [1, 3], "position": 1}
    ]
    assert ack_allocation_exports.ack_refill_queue([]) == []


def test_slot_times_and_expiry_on_empty_db(tmp_path):
    db_path = _seed_db(tmp_path)
    assert store.ack_refill_slot_times(db_path, 1) == {}
    assert store.expire_orphan_refill_slots(db_path) == []


def test_matched_counts_round_trip_through_store(tmp_path):
    db_path = str(tmp_path / "ts_matched.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE warning_acknowledgements (id INTEGER PRIMARY KEY,"
        " dataset_id INTEGER, column_name TEXT, rule TEXT,"
        " last_matched_count INTEGER, last_matched_run_id INTEGER,"
        " last_refill_at TEXT)"
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements VALUES"
        " (1, 1, 'email', 'required', NULL, NULL, NULL)"
    )
    conn.execute(
        "INSERT INTO warning_acknowledgements VALUES"
        " (2, 1, NULL, 'unique', NULL, NULL, NULL)"
    )
    conn.execute(
        "CREATE TABLE ack_matched_history (id INTEGER PRIMARY KEY,"
        " acknowledgement_id INTEGER, run_id INTEGER,"
        " matched_count INTEGER, created_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE ack_refill_slots (dataset_id INTEGER,"
        " column_name TEXT, rule TEXT, queue_time TEXT, updated_at TEXT)"
    )
    conn.commit()
    conn.close()

    class FakeMatcher:
        ack_info = {1: {"matched": 4}, 2: {"matched": 0}}
        refill_credited = []

    store.record_ack_matched_counts(db_path, FakeMatcher(), 42)
    conn = sqlite3.connect(db_path)
    assert conn.execute(
        "SELECT id, last_matched_count, last_matched_run_id"
        " FROM warning_acknowledgements ORDER BY id"
    ).fetchall() == [(1, 4, 42), (2, 0, 42)]
    assert conn.execute(
        "SELECT acknowledgement_id, run_id, matched_count"
        " FROM ack_matched_history ORDER BY id"
    ).fetchall() == [(1, 42, 4), (2, 42, 0)]
    conn.close()
    # A matcher without ack_info is a no-op.
    store.record_ack_matched_counts(db_path, object(), 43)
    conn = sqlite3.connect(db_path)
    assert conn.execute(
        "SELECT COUNT(*) FROM ack_matched_history"
    ).fetchone()[0] == 2
    conn.close()


def test_patch_asymmetry(monkeypatch):
    original = ack_allocation.set_ack_aggregate_cap
    sentinel = object()
    monkeypatch.setattr(acks, "set_ack_aggregate_cap", sentinel)
    assert acks.set_ack_aggregate_cap is sentinel
    assert store.set_ack_aggregate_cap is original
    assert ack_allocation_exports.set_ack_aggregate_cap is original
    monkeypatch.setattr(
        ack_allocation_exports, "set_ack_aggregate_cap", sentinel
    )
    assert ack_allocation_exports.set_ack_aggregate_cap is sentinel
    assert store.set_ack_aggregate_cap is original
    monkeypatch.setattr(ack_allocation, "set_ack_aggregate_cap", sentinel)
    assert ack_allocation.set_ack_aggregate_cap is sentinel
    assert store.set_ack_aggregate_cap is original
