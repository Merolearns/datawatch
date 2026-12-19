"""Track LJ: refill queue and matched counts extracted to ack_refill."""

import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import ack_allocation
import ack_core
import ack_refill
import acks
import monitor
import store

NAMES = [
    "ack_refill_slot_times", "ack_refill_queue",
    "expire_orphan_refill_slots", "record_ack_matched_counts",
]


def test_identity_across_modules():
    assert len(NAMES) == 4
    for name in NAMES:
        assert getattr(ack_refill, name) is getattr(
            ack_allocation, name), name
        assert getattr(acks, name) is getattr(ack_refill, name), name
        assert getattr(store, name) is getattr(ack_refill, name), name
    for const in ("REFILL_SLOT_ORPHAN_DAYS", "ACK_MATCHED_HISTORY_KEEP"):
        assert getattr(ack_refill, const) is getattr(
            ack_core, const), const
        assert getattr(ack_allocation, const) is getattr(
            ack_core, const), const
    # Resident cap setters stay in ack_allocation.
    assert ack_allocation.set_ack_aggregate_cap is (
        acks.set_ack_aggregate_cap)
    assert not hasattr(ack_refill, "set_ack_aggregate_cap")


def test_leaf_imports_without_allocation_acks_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_refill; "
        "assert 'ack_allocation' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_refill_queue_round_trip():
    ack_list = [
        {"id": 2, "active": True, "column_name": "region",
         "rule": "allowed", "created_at": "2026-01-02T00:00:00+00:00",
         "last_refill_at": None},
        {"id": 1, "active": True, "column_name": "channel",
         "rule": "allowed", "created_at": "2026-01-01T00:00:00+00:00",
         "last_refill_at": "2026-01-03T00:00:00+00:00"},
        {"id": 3, "active": False, "column_name": "channel",
         "rule": "allowed", "created_at": "2026-01-01T00:00:00+00:00",
         "last_refill_at": None},
    ]
    queue = ack_refill.ack_refill_queue(ack_list)
    assert [entry["column_name"] for entry in queue] == [
        "region", "channel"]
    assert [entry["position"] for entry in queue] == [1, 2]
    assert queue[0]["member_ids"] == [2]
    assert queue[1]["credited"] is True
    # A persisted slot clock moves the slot and marks it credited.
    queue = ack_refill.ack_refill_queue(
        ack_list,
        slot_queue_times={
            ("region", "allowed"): "2026-01-04T00:00:00+00:00"})
    assert queue[-1]["column_name"] == "region"
    assert queue[-1]["credited"] is True
    assert ack_refill.ack_refill_queue([]) == []


def test_matched_counts_and_orphan_expiry_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "channel", "type": "string",
             "allowed": ["web", "store"],
             "severity_rules": {"allowed": "warning"}}]})
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id),
        "channel\npartner\n", "data.csv", source="manual")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value="partner")
    assert error is None

    class FakeMatcher:
        ack_info = {ack_id: {"matched": 2, "column": "channel",
                             "rule": "allowed"}}
        refill_credited = [ack_id]

    ack_refill.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=True)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT last_matched_count, last_matched_run_id,"
            " last_refill_at FROM warning_acknowledgements"
            " WHERE id = ?", (ack_id,)).fetchone()
        history = conn.execute(
            "SELECT matched_count FROM ack_matched_history"
            " WHERE acknowledgement_id = ?", (ack_id,)).fetchall()
    assert row["last_matched_count"] == 2
    assert row["last_matched_run_id"] == run_id
    assert row["last_refill_at"] is not None
    assert [r["matched_count"] for r in history] == [2]
    slots = ack_refill.ack_refill_slot_times(db, dataset_id)
    assert slots[("channel", "allowed")] == row["last_refill_at"]
    # Scheduled re-checks never move the rotation.
    ack_refill.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=False)
    assert ack_refill.ack_refill_slot_times(
        db, dataset_id) == slots
    # With every member gone and the slot clock old, expiry
    # removes the persisted slot exactly once.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "DELETE FROM warning_acknowledgements WHERE id = ?",
            (ack_id,))
        conn.execute(
            "UPDATE ack_refill_slots"
            " SET updated_at = '2026-01-01T00:00:00+00:00'")
    now = datetime(2027, 6, 1, tzinfo=timezone.utc)
    expired = ack_refill.expire_orphan_refill_slots(db, now=now)
    assert len(expired) == 1
    assert expired[0]["column_name"] == "channel"
    assert ack_refill.ack_refill_slot_times(db, dataset_id) == {}
    assert ack_refill.expire_orphan_refill_slots(db, now=now) == []
