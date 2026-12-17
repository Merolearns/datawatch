"""Track FN: ack lifecycle extracted to ack_lifecycle."""

import subprocess
import sys
from pathlib import Path

import ack_lifecycle
import acks
import store

NAMES = [
    "_record_snapshot_history", "_provisional_ack",
    "backfill_legacy_acknowledgements",
    "confirm_backfill_acknowledgement",
    "adjust_backfill_acknowledgement",
    "rollback_backfill_acknowledgement",
    "provisional_backfills_expiring",
    "confirm_expired_provisional_backfills",
    "set_ack_review_deadline", "mark_ack_review_alerted",
    "snooze_ack_review_deadline", "clear_ack_review_deadline",
    "set_dataset_archived", "ack_review_queue",
    "near_ceiling_acknowledgements", "upcoming_ack_expiries",
    "latest_warning_groups",
]


def test_identity_across_acks_and_store():
    assert len(NAMES) == 17
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_lifecycle, name), name
        assert getattr(store, name) is getattr(ack_lifecycle, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_lifecycle; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def _dataset(db):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "amount", "type": "number", "required": True}]})
    return user_id, dataset_id


def test_archive_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id = _dataset(db)
    ok, error = acks.set_dataset_archived(db, dataset_id, user_id, True)
    assert (ok, error) == (True, None)
    assert store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = store.set_dataset_archived(db, dataset_id, user_id, False)
    assert (ok, error) == (True, None)
    assert not store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = acks.set_dataset_archived(db, dataset_id, 999999, True)
    assert not ok and error


def test_empty_queues_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id = _dataset(db)
    assert ack_lifecycle.ack_review_queue(db, user_id) == {}
    assert acks.near_ceiling_acknowledgements(db, user_id) == {}
    assert store.upcoming_ack_expiries(db, user_id) == {}
    assert acks.provisional_backfills_expiring(db) == []
    assert ack_lifecycle.confirm_expired_provisional_backfills(db) == []
    run_id, groups, truncated = acks.latest_warning_groups(db, dataset_id)
    assert run_id is None and groups == [] and not truncated
