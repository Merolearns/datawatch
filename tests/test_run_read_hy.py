"""Track HY pins: run read queries in a leaf module.

The run read slice moved verbatim from dataset_crud.py into
run_read.py. dataset_crud re-exports every moved name
identically, so datasets and store names are the same objects
and callers are unchanged. run_read is canonical for patching
these functions.
"""

import subprocess
import sys
from pathlib import Path

import dataset_crud
import datasets
import run_read
import store

MOVED_NAMES = ["list_runs", "get_run", "latest_runs"]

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
            run_read, name
        ), name
        assert getattr(datasets, name) is getattr(
            run_read, name
        ), name
        assert getattr(store, name) is getattr(run_read, name), name


def test_leaf_does_not_import_dataset_crud():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import run_read; "
        "assert 'dataset_crud' not in sys.modules; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_run_read_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "hyuser", "pw-hy-12345")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    run_id = store.save_run(db, dataset_id, "orders.csv", RESULT)
    runs = run_read.list_runs(db, dataset_id)
    assert [run["id"] for run in runs] == [run_id]
    assert runs[0]["score"] == 100.0
    run = run_read.get_run(db, run_id)
    assert run["dataset_id"] == dataset_id
    assert run["violations"] == []
    latest = run_read.latest_runs(db, user_id)
    assert [entry["id"] for entry in latest] == [run_id]
    assert latest[0]["dataset_name"] == "orders"


def test_run_read_missing_and_empty(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "hyempty", "pw-hy-12345")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    assert run_read.list_runs(db, dataset_id) == []
    assert run_read.latest_runs(db, user_id) == []
    assert run_read.get_run(db, 999999) is None
