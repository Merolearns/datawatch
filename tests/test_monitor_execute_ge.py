"""Track GE: run execution extracted from monitor.

monitor re-exports every moved name identically. The leaf never
imports monitor; monitor wires resolvers so patching
monitor.evaluate_alerts still reaches the run path.
"""

import subprocess
import sys

import monitor
import run_execution
import store

MOVED = (
    "URL_FILENAME", "URL_XLSX_FILENAME", "URL_JSON_FILENAME",
    "URL_NDJSON_FILENAME", "_fetch_slots", "_fetch_accounts",
    "_fetch_lock", "fetch_slot", "fetched_file", "execute_run",
    "_after_delivery", "_purge_run_sources",
)


def test_moved_names_reexport_identically():
    for name in MOVED:
        assert getattr(monitor, name) is getattr(
            run_execution, name), name
    assert run_execution.logger.name == "monitor"


def test_leaf_imports_without_monitor():
    code = (
        "import sys, run_execution; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        cwd=str(__file__).rsplit("/tests/", 1)[0])


def test_fetch_slot_and_fetched_file_round_trip():
    with monitor.fetch_slot(account_id=424242) as admitted:
        assert admitted is True
        with monitor.fetch_slot(account_id=424242) as again:
            assert again is False
    with monitor.fetch_slot(account_id=424242) as admitted:
        assert admitted is True
    text, table, name, kind, _enc = monitor.fetched_file(
        b"id,name\n1,alpha\n", "text/csv")
    assert text.startswith("id,name")
    assert table is None and name == monitor.URL_FILENAME
    assert kind == "csv"


def test_execute_run_round_trip_and_alert_seam(tmp_path, monkeypatch):
    db = str(tmp_path / "ge.db")
    store.init_db(db)
    user_id = store.create_user(db, "ge-owner", "password123")
    dataset_id = store.create_dataset(
        db, user_id, "Orders",
        {"columns": [{"name": "id", "type": "integer",
                      "required": True}]})
    dataset = store.get_dataset(db, dataset_id)
    seen = []
    monkeypatch.setattr(
        monitor, "evaluate_alerts",
        lambda *a, **k: seen.append(a[3]))
    run_id, result = monitor.execute_run(
        db, dataset, "id\n1\n2\n", "orders.csv")
    assert result["passed"] is True
    assert result["score"] == 100.0
    assert seen == [run_id]
    assert store.get_run(db, run_id) is not None


def test_all_resolver_seams_late_bind(monkeypatch):
    for resolver, name in (
        (run_execution.evaluate_alerts_resolver, "evaluate_alerts"),
        (run_execution.dispatch_ack_backfill_alerts_resolver,
         "dispatch_ack_backfill_alerts"),
        (run_execution.dispatch_transition_completions_resolver,
         "dispatch_transition_completions"),
    ):
        sentinel = object()
        monkeypatch.setattr(monitor, name, sentinel)
        assert resolver() is sentinel, name
