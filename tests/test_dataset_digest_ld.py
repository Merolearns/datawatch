"""Track LD pins: delivery and digest read queries in dataset_digest.

recent_deliveries and digest_rows moved verbatim from datasets.py
into dataset_digest.py. datasets re-exports both names identically,
so store names are the same objects and callers are unchanged.
dataset_digest is canonical for patching the moved names.
"""

import subprocess
import sys
from pathlib import Path

import dataset_digest
import datasets
import store

NAMES = ["recent_deliveries", "digest_rows"]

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
    assert len(NAMES) == 2
    for name in NAMES:
        assert getattr(dataset_digest, name) is getattr(
            datasets, name
        ), name
        assert getattr(store, name) is getattr(
            dataset_digest, name
        ), name
    # Dependencies resolve to the canonical objects.
    assert dataset_digest._connect is datasets._connect
    import engine

    assert dataset_digest.engine is engine
    assert dataset_digest._is_sample_contract_json is (
        datasets._dataset_crud_module._is_sample_contract_json
    )


def test_leaf_imports_without_datasets_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_digest; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def _seed(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    return db, user_id, dataset_id


def test_recent_deliveries_round_trip(tmp_path):
    db, user_id, dataset_id = _seed(tmp_path)
    run_id = store.save_run(db, dataset_id, "orders.csv", RESULT)
    scheduled_id = store.save_run(
        db, dataset_id, "orders.csv", RESULT, source="scheduled"
    )
    assert run_id != scheduled_id
    rows = dataset_digest.recent_deliveries(db, dataset_id)
    assert len(rows) == 1
    assert rows[0]["score"] == 100.0
    assert rows[0]["errors"] == 0
    assert dataset_digest.recent_deliveries(db, dataset_id, limit=0) == []
    assert dataset_digest.recent_deliveries(db, 999999) == []


def test_digest_rows_round_trip(tmp_path):
    db, user_id, dataset_id = _seed(tmp_path)
    store.save_run(db, dataset_id, "orders.csv", RESULT)
    rows = dataset_digest.digest_rows(db, user_id, "2000-01-01T00:00:00Z")
    assert len(rows) == 1
    entry = rows[0]
    assert entry["id"] == dataset_id
    assert entry["name"] == "orders"
    assert entry["deliveries"] == 1
    assert entry["avg_score"] == 100.0
    assert entry["first_score"] == 100.0
    assert entry["last_score"] == 100.0
    assert entry["warnings_total"] == 0
    assert entry["alerts_fired"] == 0
    assert entry["share_links_opened"] == 0
    assert entry["is_sample"] is False
    assert entry["acknowledgement_excess_reasons"] == {}
    # A window after the run excludes it; another user sees nothing.
    later = dataset_digest.digest_rows(db, user_id, "2999-01-01T00:00:00Z")
    assert later[0]["deliveries"] == 0
    assert later[0]["avg_score"] is None
    assert dataset_digest.digest_rows(db, 999999, "2000-01-01T00:00:00Z") == []
