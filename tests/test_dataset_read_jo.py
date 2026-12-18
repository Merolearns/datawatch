"""Track JO pins: dataset read queries in a leaf module.

The dataset read slice moved verbatim from dataset_crud.py into
dataset_read.py. dataset_crud re-exports every moved name
identically, so datasets and store names are the same objects
and callers are unchanged. dataset_read is canonical for
patching these functions.
"""

import subprocess
import sys
from pathlib import Path

import dataset_crud
import dataset_read
import datasets
import store

MOVED_NAMES = ["list_datasets", "dataset_health", "get_dataset"]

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
    assert len(MOVED_NAMES) == 3
    for name in MOVED_NAMES:
        assert getattr(dataset_crud, name) is getattr(
            dataset_read, name
        ), name
        assert getattr(datasets, name) is getattr(
            dataset_read, name
        ), name
        assert getattr(store, name) is getattr(dataset_read, name), name


def test_leaf_does_not_import_dataset_crud():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_read; "
        "assert 'dataset_crud' not in sys.modules; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_dataset_read_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "jouser", "pw-jo-12345")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    store.save_run(db, dataset_id, "orders.csv", RESULT)
    listed = dataset_read.list_datasets(db, user_id)
    assert [entry["id"] for entry in listed] == [dataset_id]
    assert listed[0]["run_count"] == 1
    assert listed[0]["last_score"] == 100.0
    assert listed[0]["is_sample"] is False
    health = dataset_read.dataset_health(db, user_id)
    assert [entry["id"] for entry in health] == [dataset_id]
    assert health[0]["run_count"] == 1
    assert health[0]["last_errors"] == 0
    assert health[0]["tags"] == []
    assert health[0]["schedule_enabled"] is False
    dataset = dataset_read.get_dataset(db, dataset_id)
    assert dataset["name"] == "orders"
    assert dataset["contract"] == CONTRACT
    assert dataset["pattern_blocked"] is False
    assert dataset["is_sample"] is False


def test_dataset_read_missing_and_empty(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "joempty", "pw-jo-12345")
    assert dataset_read.list_datasets(db, user_id) == []
    assert dataset_read.dataset_health(db, user_id) == []
    assert dataset_read.get_dataset(db, 999999) is None
