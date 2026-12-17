"""Track GC pins: dataset and run CRUD in a leaf module.

The CRUD slice moved verbatim from datasets.py into
dataset_crud.py. datasets re-exports every moved name
identically, so store names are the same objects and callers are
unchanged. Quota constants and checks stay in datasets, wired
into the leaf at import time, so patching datasets.MAX_* keeps
biting. dataset_crud is canonical for patching _utc_now.
"""

import subprocess
import sys
from pathlib import Path

import dataset_crud
import datasets
import store

MOVED_NAMES = [
    "_insert_dataset", "create_dataset", "create_dataset_once",
    "list_datasets", "dataset_health", "get_dataset",
    "set_pattern_blocked", "is_pattern_blocked", "save_run",
    "list_runs", "get_run", "latest_runs", "set_last_csv",
    "get_last_csv",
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
    assert len(MOVED_NAMES) == 14
    for name in MOVED_NAMES:
        assert getattr(datasets, name) is getattr(
            dataset_crud, name
        ), name
        assert getattr(store, name) is getattr(
            dataset_crud, name
        ), name
    # Quota helpers wired into the leaf are the datasets objects.
    assert dataset_crud._check_dataset_quota is (
        datasets._check_dataset_quota
    )
    assert dataset_crud._check_run_quota is (
        datasets._check_run_quota
    )
    assert dataset_crud._personal_workspace_id is (
        datasets._personal_workspace_id
    )


def test_leaf_does_not_import_datasets_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_crud; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_dataset_run_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    assert store.get_dataset(db, dataset_id)["name"] == "orders"
    assert [d["id"] for d in store.list_datasets(db, user_id)] == [
        dataset_id
    ]
    assert store.dataset_health(db, user_id)
    run_id = store.save_run(db, dataset_id, "orders.csv", RESULT)
    assert store.get_run(db, run_id)["score"] == 100.0
    assert [r["id"] for r in store.list_runs(db, dataset_id)] == [
        run_id
    ]
    assert [r["id"] for r in store.latest_runs(db, user_id)] == [
        run_id
    ]
    store.set_last_csv(db, dataset_id, "order_id\n1\n", "orders.csv")
    last = store.get_last_csv(db, dataset_id)
    assert last["filename"] == "orders.csv"
    assert store.is_pattern_blocked(db, dataset_id) in (0, False)


def test_quota_patch_through_datasets_still_bites(
    tmp_path, monkeypatch
):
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
