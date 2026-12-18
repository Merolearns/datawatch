"""Track KE: provisional expiry extracted to
ack_provisional_expiry."""

import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ack_lifecycle
import ack_provisional_expiry
import acks
import store

NAMES = [
    "provisional_backfills_expiring",
    "confirm_expired_provisional_backfills",
]


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(ack_provisional_expiry, name)
        assert getattr(ack_lifecycle, name) is leaf, name
        assert getattr(acks, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_imports_without_lifecycle():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_provisional_expiry; "
        "assert 'ack_lifecycle' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def _seed(db, provisional_until):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "amount", "type": "number",
             "required": True}]})
    conn = sqlite3.connect(db)
    cur = conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (dataset_id, column_name, rule, scope, created_at,"
        "  ceiling, backfill_provisional_until)"
        " VALUES (?, 'amount', 'type', 'until_revoked',"
        "         '2026-12-01T00:00:00+00:00', 5, ?)",
        (dataset_id, provisional_until))
    conn.commit()
    ack_id = cur.lastrowid
    conn.close()
    return dataset_id, ack_id


def test_expiring_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    soon = (now + timedelta(days=1)).isoformat()
    dataset_id, ack_id = _seed(db, soon)
    rows = ack_provisional_expiry.provisional_backfills_expiring(
        db, now=now)
    assert [row["id"] for row in rows] == [ack_id]
    assert rows[0]["dataset_id"] == dataset_id
    assert rows[0]["dataset_name"] == "orders"
    far = ack_provisional_expiry.provisional_backfills_expiring(
        db, now=now - timedelta(days=10))
    assert far == []


def test_confirm_expired_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    past = (now - timedelta(days=1)).isoformat()
    dataset_id, ack_id = _seed(db, past)
    confirmed = (
        ack_provisional_expiry
        .confirm_expired_provisional_backfills(db, now=now))
    assert [row["id"] for row in confirmed] == [ack_id]
    assert confirmed[0]["dataset_id"] == dataset_id
    assert confirmed[0]["ceiling"] == 5
    again = (
        ack_provisional_expiry
        .confirm_expired_provisional_backfills(db, now=now))
    assert again == []
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT backfill_provisional_until,"
        " backfill_confirmed_at FROM warning_acknowledgements"
        " WHERE id = ?", (ack_id,)).fetchone()
    conn.close()
    assert row[0] is None
    assert row[1] == now.isoformat()
