"""Track IR: ack queues extracted to ack_queues."""

import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import ack_lifecycle
import ack_queues
import ack_review
import acks
import store
import timeutil

NAMES = [
    "ack_review_queue", "near_ceiling_acknowledgements",
    "upcoming_ack_expiries", "latest_warning_groups",
]


def test_identity_across_modules():
    assert len(NAMES) == 4
    for name in NAMES:
        leaf = getattr(ack_queues, name)
        assert getattr(ack_review, name) is leaf, name
        assert getattr(ack_lifecycle, name) is leaf, name
        assert getattr(acks, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_imports_without_review():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_queues; "
        "assert 'ack_review' not in sys.modules; "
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
            {"name": "amount", "type": "number",
             "required": True}]})
    version = store.get_dataset(
        db, dataset_id)["current_contract_version_id"]
    return user_id, dataset_id, version


def test_empty_queues_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id, _version = _dataset(db)
    assert ack_queues.ack_review_queue(db, user_id) == {}
    assert ack_queues.near_ceiling_acknowledgements(
        db, user_id) == {}
    assert ack_queues.upcoming_ack_expiries(db, user_id) == {}
    run_id, groups, truncated = (
        ack_queues.latest_warning_groups(db, dataset_id))
    assert run_id is None and groups == [] and not truncated


def test_populated_queues_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id, version = _dataset(db)
    now = timeutil.utc_now()
    deadline = (now + timedelta(days=3)).isoformat()
    expiry = (now + timedelta(days=2)).isoformat()
    with sqlite3.connect(db) as conn:
        # Legacy ack (no ceiling) with a review deadline.
        conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name,"
            "  rule, scope, created_at, review_deadline_at)"
            " VALUES (?, ?, 'amount', 'required', 'value',"
            "  ?, ?)",
            (dataset_id, version, now.isoformat(), deadline))
        # Guarded ack near its ceiling, expiring soon.
        conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, contract_version_id, column_name,"
            "  rule, scope, created_at, expires_at, ceiling,"
            "  observed_count, last_matched_count)"
            " VALUES (?, ?, 'amount', 'required', 'value',"
            "  ?, ?, 10, 8, 9)",
            (dataset_id, version, now.isoformat(), expiry))
    queue = ack_queues.ack_review_queue(db, user_id, now=now)
    assert queue[dataset_id]["review_deadline"] == 1
    assert queue[dataset_id]["review_paused"] == 0
    assert queue[dataset_id]["earliest_deadline"] == deadline
    near = ack_queues.near_ceiling_acknowledgements(
        db, user_id, now=now)
    assert [a["ceiling"] for a in near[dataset_id]] == [10]
    assert ack_queues.upcoming_ack_expiries(
        db, user_id, now=now) == {dataset_id: 1}
