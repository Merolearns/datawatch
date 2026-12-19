"""Track MF pins: due-check running in its own leaf.

_add_minutes, run_due_checks, and _retention_cleanup moved
verbatim from scheduler.py into scheduler_due.py. scheduler
and monitor re-export the moved names identically, so
callers are unchanged. scheduler_due is canonical for
patching the moved names.
"""

import pickle
import subprocess
import sys

import pytest

import monitor
import scheduler
import scheduler_due
import store

MOVED_NAMES = [
    "_add_minutes", "run_due_checks", "_retention_cleanup",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
CLEAN_CSV = "order_id,amount\n1,10\n2,20\n"


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 3
    for name in MOVED_NAMES:
        assert getattr(scheduler, name) is getattr(
            scheduler_due, name), name
    # monitor binds the private helpers from scheduler at
    # import time, so they are the leaf objects too.
    for name in ("_add_minutes", "_retention_cleanup"):
        assert getattr(monitor, name) is getattr(
            scheduler_due, name), name
    assert scheduler_due.logger is scheduler.logger
    assert scheduler_due.logger.name == "monitor"
    assert pickle.loads(pickle.dumps(
        scheduler.run_due_checks)) is scheduler_due.run_due_checks


def test_leaf_imports_without_scheduler_or_monitor():
    code = (
        "import scheduler_due, sys; "
        "assert 'scheduler' not in sys.modules; "
        "assert 'monitor' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "mf.db")
    store.init_db(path)
    user_id = store.create_user(path, "tester", "hash")
    dataset_id = store.create_dataset(path, user_id, "orders", CONTRACT)
    return path, store.get_dataset(path, dataset_id)


def test_helpers_and_empty_round_trip(db):
    path, _dataset = db
    assert scheduler_due._add_minutes(
        "2026-12-12T00:00:00+00:00", 60) == "2026-12-12T01:00:00+00:00"
    # No datasets are due and retention has nothing to prune:
    # both are quiet no-ops.
    scheduler_due._retention_cleanup(path, "2026-12-12T00:00:00+00:00")
    assert scheduler_due.run_due_checks(
        path, now="2026-12-12T00:00:00+00:00",
        execute_run=monitor.execute_run,
        fetch_slot=monitor.fetch_slot,
        fetched_file=monitor.fetched_file) == []


def test_run_due_checks_round_trip(db):
    path, dataset = db
    monitor.execute_run(path, dataset, CLEAN_CSV, "clean.csv")
    store.upsert_schedule(path, dataset["id"], 60, True)
    with store._connect(path) as conn:
        conn.execute(
            "UPDATE schedules SET next_run_at = '2000-01-01T00:00:00+00:00'"
        )
    made = scheduler_due.run_due_checks(
        path, now="2026-12-12T00:00:00+00:00",
        execute_run=monitor.execute_run,
        fetch_slot=monitor.fetch_slot,
        fetched_file=monitor.fetched_file)
    assert len(made) == 1
    assert made[0]["dataset_id"] == dataset["id"]
    assert len(store.list_runs(path, dataset["id"])) == 2
    schedule = store.get_schedule(path, dataset["id"])
    assert schedule["next_run_at"] == "2026-12-12T01:00:00+00:00"
    # The schedule is no longer due at the same instant.
    assert scheduler_due.run_due_checks(
        path, now="2026-12-12T00:00:00+00:00",
        execute_run=monitor.execute_run,
        fetch_slot=monitor.fetch_slot,
        fetched_file=monitor.fetched_file) == []
