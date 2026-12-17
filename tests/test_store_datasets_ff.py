"""Track FF pins: datasets, runs, schedules, and alerts in a leaf.

The per-account quotas, dataset and run CRUD, schedules, alert
rules, digest rows, and alerts moved verbatim from store.py into
the leaf module datasets.py. store re-exports every moved name
identically, constants and the QuotaExceeded class included, so
callers are unchanged. datasets is canonical for patching the
quota constants and _utc_now: the quota checks and save_run read
them there.
"""

import subprocess
import sys
from pathlib import Path

import datasets
import store

MOVED_NAMES = [
    "MAX_DATASETS_PER_ACCOUNT", "MAX_RUNS_PER_ACCOUNT",
    "MAX_SOURCE_BYTES_PER_ACCOUNT",
    "MAX_RUN_SOURCE_BYTES_PER_ACCOUNT", "QuotaExceeded",
    "_personal_workspace_id", "_check_dataset_quota",
    "_account_run_count", "_check_run_quota", "check_run_quota",
    "_source_bytes", "check_source_quota", "_insert_dataset",
    "create_dataset", "create_dataset_once", "list_datasets",
    "dataset_health", "get_dataset", "set_pattern_blocked",
    "is_pattern_blocked", "save_run", "list_runs", "get_run",
    "latest_runs", "set_last_csv", "get_last_csv",
    "upsert_schedule", "_add_minutes", "get_schedule",
    "list_due_schedules", "touch_schedule", "set_alert_rules",
    "get_alert_rules", "recent_deliveries", "digest_rows",
    "create_alert", "list_alerts", "unread_alert_count",
    "acknowledge_alert",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}

RESULT = {
    "total_rows": 3,
    "score": 100.0,
    "checks_run": 3,
    "column_stats": {},
    "summary": {"errors": 0},
    "violations": [],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 39
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(datasets, name), name
    # Values pinned against the pre-move baseline, not just
    # store-to-leaf identity.
    assert datasets.MAX_DATASETS_PER_ACCOUNT == 100
    assert datasets.MAX_RUNS_PER_ACCOUNT == 10_000
    assert datasets.MAX_SOURCE_BYTES_PER_ACCOUNT == 250_000_000
    assert datasets.MAX_RUN_SOURCE_BYTES_PER_ACCOUNT == 100_000_000
    assert issubclass(datasets.QuotaExceeded, ValueError)


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import datasets; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_dataset_run_schedule_alert_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    assert store.get_dataset(db, dataset_id)["name"] == "orders"
    assert [d["id"] for d in store.list_datasets(db, user_id)] == [
        dataset_id
    ]
    run_id = store.save_run(db, dataset_id, "orders.csv", RESULT)
    assert store.get_run(db, run_id)["score"] == 100.0
    assert [r["id"] for r in store.list_runs(db, dataset_id)] == [
        run_id
    ]
    store.upsert_schedule(db, dataset_id, 60, True)
    assert store.get_schedule(db, dataset_id)["interval_minutes"] == 60
    alert_id = store.create_alert(
        db, dataset_id, run_id, "score", "score dropped",
    )
    assert store.unread_alert_count(db, user_id) == 1
    assert store.acknowledge_alert(db, alert_id, user_id)
    assert store.unread_alert_count(db, user_id) == 0
    assert [a["id"] for a in store.list_alerts(db, user_id)] == [
        alert_id
    ]


def test_quota_patch_through_leaf_bites(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    store.create_dataset(db, user_id, "orders", CONTRACT)
    try:
        store.create_dataset(db, user_id, "more", CONTRACT)
    except store.QuotaExceeded:
        pass
    else:
        raise AssertionError("second dataset should hit the quota")
