"""Track FS pins: run summaries and pruning in a leaf module.

The run summary and retention pruning helpers moved verbatim
from store.py into run_history.py. store re-exports every moved
name identically, so callers are unchanged. run_history is
canonical for patching internal calls.
"""

import subprocess
import sys
from pathlib import Path

import run_history
import store

MOVED_NAMES = [
    "get_run_source_text",
    "run_has_source_text",
    "previous_run",
    "previous_delivery",
    "_run_summary",
    "_SUMMARY_COLUMNS",
    "_SUMMARY_FROM",
    "previous_run_summary",
    "run_summaries",
    "prune_runs",
    "list_retention_dataset_ids",
    "latest_delivery_run",
    "purge_run_sources",
]

CONTRACT = {
    "name": "codes",
    "columns": [{"name": "code", "type": "string", "required": True}],
}


def _result(errors=0):
    return {
        "score": 100.0 if not errors else 50.0,
        "total_rows": 2,
        "checks_run": 2,
        "column_stats": {},
        "summary": {"errors": errors, "warnings": 0},
        "violations": [],
    }


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 13
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(run_history, name), name


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import run_history; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_summaries_round_trip(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "codes", CONTRACT)
    first = store.save_run(
        db, dataset_id, "a.csv", _result(),
        source_csv_text="code\nA\nB\n",
    )
    second = store.save_run(db, dataset_id, "b.csv", _result(errors=1))
    assert store.get_run_source_text(db, first) == "code\nA\nB\n"
    assert store.run_has_source_text(db, first)
    assert not store.run_has_source_text(db, second)
    assert store.previous_run(db, dataset_id, second)["id"] == first
    assert store.previous_run(db, dataset_id, first) is None
    assert store.previous_delivery(db, dataset_id)["id"] == second
    summaries = store.run_summaries(db, dataset_id)
    assert [s["id"] for s in summaries] == [second, first]
    assert summaries[0]["violations_total"] == 0
    previous = store.previous_run_summary(db, dataset_id, second)
    assert previous["id"] == first
    assert store.previous_run_summary(db, dataset_id, first) is None
    latest = store.latest_delivery_run(
        db, dataset_id, "2000-01-01T00:00:00+00:00",
        "2999-01-01T00:00:00+00:00",
    )
    assert latest["id"] == second


def test_prune_and_purge_round_trip(tmp_path):
    db = str(tmp_path / "test.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "codes", CONTRACT)
    for index in range(3):
        store.save_run(
            db, dataset_id, f"{index}.csv", _result(),
            source_csv_text="code\nA\nB\n",
        )
    assert store.list_retention_dataset_ids(db) == []
    assert store.prune_runs(db, dataset_id) == 0
    assert store.set_retention(db, dataset_id, user_id, max_runs=2)
    assert store.list_retention_dataset_ids(db) == [dataset_id]
    assert store.prune_runs(db, dataset_id) == 1
    assert len(store.run_summaries(db, dataset_id)) == 2
    store.purge_run_sources(db, user_id, max_bytes=1)
    kept = store.run_summaries(db, dataset_id)
    assert store.get_run_source_text(db, kept[0]["id"]) is None
