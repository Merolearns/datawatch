"""Track GP: ack review/archive/queues extracted to ack_review."""

import subprocess
import sys
from pathlib import Path

import ack_lifecycle
import ack_review
import acks
import store

NAMES = [
    "_record_snapshot_history", "set_ack_review_deadline",
    "mark_ack_review_alerted", "snooze_ack_review_deadline",
    "clear_ack_review_deadline", "set_dataset_archived",
    "ack_review_queue", "near_ceiling_acknowledgements",
    "upcoming_ack_expiries", "latest_warning_groups",
]


def test_identity_across_modules():
    assert len(NAMES) == 10
    for name in NAMES:
        assert getattr(ack_review, name) is getattr(
            ack_lifecycle, name), name
        assert getattr(acks, name) is getattr(ack_review, name), name
        assert getattr(store, name) is getattr(ack_review, name), name


def test_leaf_imports_without_lifecycle():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_review; "
        "assert 'ack_lifecycle' not in sys.modules; "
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
    ok, error = ack_review.set_dataset_archived(
        db, dataset_id, user_id, True)
    assert (ok, error) == (True, None)
    assert store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = ack_review.set_dataset_archived(
        db, dataset_id, user_id, False)
    assert (ok, error) == (True, None)
    assert not store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = ack_review.set_dataset_archived(
        db, dataset_id, 999999, True)
    assert not ok and error


def test_empty_queues_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id = _dataset(db)
    assert ack_review.ack_review_queue(db, user_id) == {}
    assert ack_review.near_ceiling_acknowledgements(db, user_id) == {}
    assert ack_review.upcoming_ack_expiries(db, user_id) == {}
    run_id, groups, truncated = ack_review.latest_warning_groups(
        db, dataset_id)
    assert run_id is None and groups == [] and not truncated
