"""Track IA: provisional owner actions extracted to ack_provisional."""

import sqlite3
import subprocess
import sys
from pathlib import Path

import ack_lifecycle
import ack_provisional
import acks
import monitor
import store

NAMES = [
    "_provisional_ack",
    "confirm_backfill_acknowledgement",
    "adjust_backfill_acknowledgement",
    "rollback_backfill_acknowledgement",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel", "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
    ],
}


def test_identity_across_modules():
    assert len(NAMES) == 4
    for name in NAMES:
        assert getattr(ack_provisional, name) is getattr(
            ack_lifecycle, name), name
        assert getattr(acks, name) is getattr(
            ack_provisional, name), name
        assert getattr(store, name) is getattr(
            ack_provisional, name), name


def test_leaf_imports_without_lifecycle():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_provisional; "
        "assert 'ack_lifecycle' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def _provisional_ack(db, value):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders", CONTRACT)
    monitor.execute_run(
        db, store.get_dataset(db, dataset_id),
        "order_id,channel\n1,partner\n", "data.csv")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="channel",
        rule="allowed", value=value)
    assert error is None
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements SET"
            " observed_count = 50, ceiling = 100,"
            " backfilled_at = '2026-12-17T00:00:00+00:00',"
            " backfill_provisional_until ="
            " '2099-01-01T00:00:00+00:00' WHERE id = ?",
            (ack_id,))
    return user_id, dataset_id, ack_id


def _row(db, ack_id):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute(
            "SELECT * FROM warning_acknowledgements WHERE id = ?",
            (ack_id,)).fetchone())


def test_adjust_and_confirm_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id, ack_id = _provisional_ack(db, "partner")
    ok, error = ack_provisional.adjust_backfill_acknowledgement(
        db, ack_id, dataset_id, user_id, ceiling=60)
    assert (ok, error) == (True, None)
    row = _row(db, ack_id)
    assert row["ceiling"] == 60
    assert row["backfill_provisional_until"] is None
    assert row["backfill_confirmed_at"] is not None
    # Confirming again is a plain error, and a non-owner is refused.
    ok, error = ack_provisional.confirm_backfill_acknowledgement(
        db, ack_id, dataset_id, user_id)
    assert not ok and "no provisional" in error
    ok, error = ack_provisional.confirm_backfill_acknowledgement(
        db, ack_id, dataset_id, 999999)
    assert not ok and error == "Dataset not found."


def test_rollback_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    user_id, dataset_id, ack_id = _provisional_ack(db, "partner")
    ok, error = ack_provisional.rollback_backfill_acknowledgement(
        db, ack_id, dataset_id, user_id)
    assert (ok, error) == (True, None)
    row = _row(db, ack_id)
    assert row["ceiling"] is None
    assert row["observed_count"] is None
    assert row["backfill_declined_at"] is not None
