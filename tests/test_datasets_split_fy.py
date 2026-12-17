"""Track FY pins: schedules, alert rules, and alerts in a leaf.

The schedule, alert-rule, and alert storage moved verbatim from
datasets.py into the leaf module schedules_alerts.py. datasets and
store re-export every moved name identically, so callers are
unchanged. schedules_alerts is canonical for patching _utc_now for
these functions.
"""

import subprocess
import sys
from pathlib import Path

import datasets
import schedules_alerts
import store

MOVED_NAMES = [
    "upsert_schedule", "_add_minutes", "get_schedule",
    "list_due_schedules", "touch_schedule", "set_alert_rules",
    "get_alert_rules", "create_alert", "list_alerts",
    "unread_alert_count", "acknowledge_alert",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    return db, user_id, dataset_id


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 11
    for name in MOVED_NAMES:
        leaf = getattr(schedules_alerts, name)
        assert getattr(datasets, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_does_not_import_datasets_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import schedules_alerts; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_schedule_round_trip(tmp_path):
    db, _user_id, dataset_id = _seed(tmp_path)
    assert store.get_schedule(db, dataset_id) is None
    schedule = store.upsert_schedule(db, dataset_id, 60, True)
    assert schedule["interval_minutes"] == 60
    assert schedule["enabled"] is True
    assert schedule["next_run_at"] is not None
    due = store.list_due_schedules(db, "2999-01-01T00:00:00+00:00")
    assert [s["dataset_id"] for s in due] == [dataset_id]
    store.touch_schedule(
        db, schedule["id"],
        "2026-01-01T00:00:00+00:00", "2026-01-01T01:00:00+00:00",
    )
    updated = store.get_schedule(db, dataset_id)
    assert updated["last_run_at"] == "2026-01-01T00:00:00+00:00"
    assert updated["next_run_at"] == "2026-01-01T01:00:00+00:00"
    store.upsert_schedule(db, dataset_id, 30, False)
    assert store.get_schedule(db, dataset_id)["enabled"] is False
    assert store.list_due_schedules(
        db, "2999-01-01T00:00:00+00:00") == []


def test_alert_rules_and_alerts_round_trip(tmp_path):
    db, user_id, dataset_id = _seed(tmp_path)
    assert store.get_alert_rules(db, dataset_id) == {
        "score_below": None,
        "errors_above": None,
        "warnings_above": None,
    }
    store.set_alert_rules(db, dataset_id, 90.0, 2, 5)
    assert store.get_alert_rules(db, dataset_id) == {
        "score_below": 90.0,
        "errors_above": 2,
        "warnings_above": 5,
    }
    alert_id = store.create_alert(
        db, dataset_id, None, "score_below", "score dropped",
        dedupe_key="fy-1",
    )
    assert alert_id is not None
    assert store.create_alert(
        db, dataset_id, None, "score_below", "score dropped",
        dedupe_key="fy-1",
    ) is None
    assert store.unread_alert_count(db, user_id) == 1
    assert [a["id"] for a in store.list_alerts(db, user_id)] == [
        alert_id
    ]
    assert not store.acknowledge_alert(db, alert_id, user_id + 999)
    assert store.unread_alert_count(db, user_id) == 1
    assert store.acknowledge_alert(db, alert_id, user_id)
    assert store.unread_alert_count(db, user_id) == 0
