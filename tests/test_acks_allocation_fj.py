"""Track FJ: ack allocation and refill extracted to ack_allocation."""

import subprocess
import sys
from pathlib import Path

import ack_allocation
import acks
import store

NAMES = [
    "set_ack_aggregate_cap", "ack_refill_slot_times",
    "ack_refill_queue", "expire_orphan_refill_slots",
    "record_ack_matched_counts", "set_ack_aggregate_deviation_cap",
]


def test_identity_across_acks_and_store():
    assert len(NAMES) == 6
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_allocation, name), name
        assert getattr(store, name) is getattr(ack_allocation, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_allocation; "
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
    queue = acks.ack_refill_queue(ack_list)
    assert [entry["column_name"] for entry in queue] == [
        "region", "channel"]
    assert [entry["position"] for entry in queue] == [1, 2]
    assert queue[0]["member_ids"] == [2]
    assert queue[1]["credited"] is True
    assert ack_allocation.ack_refill_queue([]) == []


def test_aggregate_cap_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "amount", "type": "number", "required": True}]})
    ok, error = acks.set_ack_aggregate_cap(db, dataset_id, user_id, 5)
    assert (ok, error) == (True, None)
    assert store.get_dataset(db, dataset_id)["ack_aggregate_cap"] == 5
    ok, error = store.set_ack_aggregate_deviation_cap(
        db, dataset_id, user_id, "2.5")
    assert (ok, error) == (True, None)
    ok, error = acks.set_ack_aggregate_cap(db, dataset_id, 999999, 5)
    assert not ok and error
    assert acks.ack_refill_slot_times(db, dataset_id) == {}
    assert acks.expire_orphan_refill_slots(db) == []
