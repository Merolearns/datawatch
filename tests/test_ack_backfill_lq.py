"""Track LQ: legacy backfill extracted to ack_backfill."""

import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import ack_backfill
import ack_core
import ack_lifecycle
import acks
import store

NAME = "backfill_legacy_acknowledgements"


def test_identity_across_modules():
    leaf = getattr(ack_backfill, NAME)
    assert getattr(ack_lifecycle, NAME) is leaf
    assert getattr(acks, NAME) is leaf
    assert getattr(store, NAME) is leaf


def test_leaf_imports_without_lifecycle():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_backfill; "
        "assert 'ack_lifecycle' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


class _Matcher:
    def __init__(self, ack_info):
        self.ack_info = ack_info


def _seed(db, rule="allowed", value="partner"):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "amount", "type": "number",
             "required": True}]})
    with sqlite3.connect(db) as conn:
        cur = conn.execute(
            "INSERT INTO warning_acknowledgements"
            " (dataset_id, column_name, rule, value, scope,"
            "  created_at)"
            " VALUES (?, 'amount', ?, ?, 'until_revoked',"
            "         '2026-12-01T00:00:00+00:00')",
            (dataset_id, rule, value))
        ack_id = cur.lastrowid
    return user_id, dataset_id, ack_id


def _row(db, ack_id):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE id = ?", (ack_id,)).fetchone())


def test_backfill_volume_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    _user_id, dataset_id, ack_id = _seed(db)
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    matcher = _Matcher({ack_id: {"legacy": True, "matched": 50}})
    backfilled = ack_backfill.backfill_legacy_acknowledgements(
        db, matcher, run_id=7, now=now)
    assert len(backfilled) == 1
    entry = backfilled[0]
    assert entry["id"] == ack_id
    assert entry["dataset_id"] == dataset_id
    assert entry["dataset_name"] == "orders"
    assert entry["observed_count"] == 50
    assert entry["ceiling"] == ack_core.ack_ceiling_for(50)
    assert entry["deviation_bound"] is None
    row = _row(db, ack_id)
    assert row["observed_count"] == 50
    assert row["ceiling"] == ack_core.ack_ceiling_for(50)
    assert row["backfilled_at"] == now.isoformat()
    assert row["backfill_provisional_until"] is not None
    # Guards are recorded once; a second delivery backfills
    # nothing because no fields are missing anymore.
    again = ack_backfill.backfill_legacy_acknowledgements(
        db, matcher, run_id=8, now=now)
    assert again == []
    # The re-exported path behaves identically.
    via_store = store.backfill_legacy_acknowledgements(
        db, _Matcher({}), run_id=9, now=now)
    assert via_store == []


def test_backfill_deviation_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    _user_id, _dataset_id, ack_id = _seed(
        db, rule="sum_equals", value=None)
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    matcher = _Matcher({ack_id: {
        "legacy": True, "matched": 1,
        "backfill_deviations": {"total": Decimal("-10")},
    }})
    backfilled = ack_backfill.backfill_legacy_acknowledgements(
        db, matcher, run_id=7, now=now)
    assert len(backfilled) == 1
    expected_bound = ack_core.ack_deviation_bound_for(
        Decimal(10))
    assert backfilled[0]["deviation_bound"] == (
        ack_core._decimal_text(expected_bound))
    row = _row(db, ack_id)
    assert row["observed_deviation"] == "-10"
    assert row["deviation_bound"] == (
        ack_core._decimal_text(expected_bound))
