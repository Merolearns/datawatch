"""Track KX: dataset archive extracted to ack_archive."""

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ack_archive
import ack_lifecycle
import ack_review
import acks
import store


def test_identity_across_modules():
    for module in (ack_review, ack_lifecycle, acks, store):
        assert module.set_dataset_archived is (
            ack_archive.set_dataset_archived), module.__name__


def test_leaf_imports_without_resident():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_archive; "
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
    return user_id, dataset_id


def test_archive_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id = _dataset(db)
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, True)
    assert (ok, error) == (True, None)
    assert store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, True)
    assert not ok and "already archived" in error
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, False)
    assert (ok, error) == (True, None)
    assert not store.get_dataset(db, dataset_id)["archived_at"]
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, False)
    assert not ok and "not archived" in error


def test_unarchive_shifts_frozen_windows(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id = _dataset(db)
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    deadline = start + timedelta(days=10)
    with store._connect(db) as conn:
        conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, column_name, rule, scope,"
            "  review_deadline_at, created_at)"
            " VALUES (?, 'amount', 'required',"
            "  'column:amount', ?, ?)",
            (dataset_id, deadline.isoformat(),
             start.isoformat()))
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, True, now=start)
    assert (ok, error) == (True, None)
    ok, error = ack_archive.set_dataset_archived(
        db, dataset_id, user_id, False,
        now=start + timedelta(days=3))
    assert (ok, error) == (True, None)
    with store._connect(db) as conn:
        row = conn.execute(
            "SELECT review_deadline_at"
            " FROM warning_acknowledgements"
            " WHERE dataset_id = ?", (dataset_id,)).fetchone()
    assert row["review_deadline_at"] == (
        deadline + timedelta(days=3)).isoformat()
