"""Track FT: ack alerts/guard/materiality extracted to ack_alerts."""

import subprocess
import sys
from pathlib import Path

import ack_alerts
import acks
import monitor
import store

NAMES = [
    "_ACK_ALERT_MARKERS",
    "acknowledgement_alert_candidates",
    "mark_acknowledgement_alerted",
    "guard_notice_pending",
    "dismiss_guard_notice",
    "set_acknowledgement_materiality",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "total",
            "type": "number",
            "required": True,
        },
    ],
    "cross_rules": [
        {
            "kind": "sum_equals",
            "column": "total",
            "expected": 100,
            "severity": "warning",
        },
    ],
}
WARN_ONLY = "order_id,total\n1,90\n"


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, WARN_ONLY, "orders.csv",
                        source="manual")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, user_id, column_name="total",
        rule="sum_equals", scope="days_30")
    assert error is None and ack_id
    return db, user_id, dataset_id, ack_id


def test_identity_across_acks_and_store():
    assert len(NAMES) == 6
    for name in NAMES:
        assert getattr(acks, name) is getattr(ack_alerts, name), name
        assert getattr(store, name) is getattr(ack_alerts, name), name


def test_leaf_imports_without_acks():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import ack_alerts, sys;"
        "assert 'acks' not in sys.modules;"
        "assert 'store' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_alert_candidates_and_mark_round_trip(tmp_path):
    db, user_id, dataset_id, ack_id = _seed(tmp_path)
    candidates = store.acknowledgement_alert_candidates(db)
    mine = [c for c in candidates if c["id"] == ack_id]
    assert len(mine) == 1
    assert mine[0]["dataset_name"] == "orders"
    assert store.mark_acknowledgement_alerted(
        db, mine[0], "expiring") is True
    # Exactly once per kind.
    assert store.mark_acknowledgement_alerted(
        db, mine[0], "expiring") is False


def test_guard_notice_and_materiality_round_trip(tmp_path):
    db, user_id, dataset_id, ack_id = _seed(tmp_path)
    assert store.guard_notice_pending(db, user_id) is False
    assert store.dismiss_guard_notice(db, user_id) is False
    ok, error = store.set_acknowledgement_materiality(
        db, ack_id, dataset_id, user_id, "5")
    assert (ok, error) == (True, None)
    # Non-owner refused; clearing works for the owner.
    ok, error = store.set_acknowledgement_materiality(
        db, ack_id, dataset_id, user_id + 999, "5")
    assert ok is False and error
    ok, error = store.set_acknowledgement_materiality(
        db, ack_id, dataset_id, user_id, "")
    assert (ok, error) == (True, None)
