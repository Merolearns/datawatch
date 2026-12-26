"""Track TI pins: the scheduler entry wrappers live in the
monitor_scheduler_wrappers leaf; monitor re-exports them, and every
collaborator is resolved through the monitor module object at call
time so the monitor patch seams behave exactly as before the split.
"""

import inspect
import os
import pickle
import subprocess
import sys
from pathlib import Path

import monitor
import monitor_scheduler_wrappers as leaf
import scheduler
import webhook_delivery

ROOT = Path(__file__).resolve().parent.parent


def test_reexport_identity():
    assert monitor.run_due_checks is leaf.run_due_checks
    assert monitor.start_scheduler is leaf.start_scheduler
    assert (monitor.evaluate_previous_secret_alert
            is leaf.evaluate_previous_secret_alert)


def test_module_homes():
    assert leaf.run_due_checks.__module__ == (
        "monitor_scheduler_wrappers")
    assert leaf.start_scheduler.__module__ == (
        "monitor_scheduler_wrappers")
    assert leaf.evaluate_previous_secret_alert.__module__ == (
        "monitor_scheduler_wrappers")


def test_signatures_preserved():
    assert list(inspect.signature(
        monitor.run_due_checks).parameters) == [
        "db_path", "now", "only_dataset_id"]
    assert list(inspect.signature(
        monitor.start_scheduler).parameters) == [
        "db_path", "interval_seconds"]
    assert list(inspect.signature(
        monitor.evaluate_previous_secret_alert).parameters) == [
        "db_path", "now", "kwargs"]


def test_fetch_resolver_returns_facade_binding():
    assert webhook_delivery._current_fetch() is monitor.run_due_checks


def test_pickle_by_leaf_path():
    for fn in (leaf.run_due_checks, leaf.start_scheduler,
               leaf.evaluate_previous_secret_alert):
        blob = pickle.dumps(fn, protocol=2)
        assert pickle.loads(blob) is fn


def _fresh_import(first_module):
    code = (
        "import {first}\n"
        "import monitor, monitor_scheduler_wrappers as leaf\n"
        "assert monitor.run_due_checks is leaf.run_due_checks\n"
        "print('ok')\n"
    ).format(first=first_module)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_import_leaf_first():
    _fresh_import("monitor_scheduler_wrappers")


def test_import_monitor_first():
    _fresh_import("monitor")


def test_run_due_checks_passes_monitor_globals(monkeypatch):
    seen = {}

    def fake_scheduler_run(db_path, **kwargs):
        seen.update(kwargs)
        return "ran"

    sentinel = object()
    monkeypatch.setattr(scheduler, "run_due_checks",
                        fake_scheduler_run)
    monkeypatch.setattr(monitor, "execute_run", sentinel)
    out = monitor.run_due_checks("db", now="N", only_dataset_id=7)
    assert out == "ran"
    assert seen["execute_run"] is sentinel
    assert seen["fetch_slot"] is monitor.fetch_slot
    assert seen["fetched_file"] is monitor.fetched_file
    assert seen["now"] == "N"
    assert seen["only_dataset_id"] == 7


def test_run_due_checks_real_round_trip(tmp_path):
    import store
    db = str(tmp_path / "empty.db")
    store.init_db(db)
    assert monitor.run_due_checks(db, now="2026-11-09T10:00:00+00:00") == []


def test_previous_secret_alert_passes_monitor_globals(monkeypatch):
    seen = {}

    def fake_scheduler_alert(db_path, **kwargs):
        seen.update(kwargs)
        return "alerted"

    deliver = object()
    slack = object()
    monkeypatch.setattr(scheduler, "evaluate_previous_secret_alert",
                        fake_scheduler_alert)
    monkeypatch.setattr(monitor, "_deliver_webhook", deliver)
    monkeypatch.setattr(monitor, "_slack_text", slack)
    out = monitor.evaluate_previous_secret_alert(
        "db", now="N", extra=3)
    assert out == "alerted"
    assert seen["_deliver_webhook"] is deliver
    assert seen["_slack_text"] is slack
    assert seen["now"] == "N"
    assert seen["extra"] == 3


def test_start_scheduler_lambdas_resolve_monitor_at_call_time(
        monkeypatch):
    captured = {}

    def fake_start(db_path, **kwargs):
        captured.update(kwargs)
        return "started"

    monkeypatch.setattr(scheduler, "start_scheduler", fake_start)
    assert monitor.start_scheduler("db", interval_seconds=5) == (
        "started")
    calls = []
    monkeypatch.setattr(
        monitor, "run_due_checks",
        lambda *a, **k: calls.append(("rdc", a, k)))
    monkeypatch.setattr(
        monitor, "evaluate_freshness",
        lambda *a, **k: calls.append(("ef", a, k)))
    captured["run_due_checks"]("db2")
    captured["evaluate_freshness"]("db3", now="X")
    assert calls == [
        ("rdc", ("db2",), {}), ("ef", ("db3",), {"now": "X"})]


def test_start_scheduler_passes_all_six_collaborators(monkeypatch):
    captured = {}

    def fake_start(db_path, interval_seconds=60, **kwargs):
        captured.update(kwargs)
        return None

    monkeypatch.setattr(scheduler, "start_scheduler", fake_start)
    monitor.start_scheduler("db")
    assert set(captured) == {
        "evaluate_freshness", "evaluate_acknowledgement_alerts",
        "evaluate_group_rename_transitions", "drain_job_queue",
        "run_due_checks", "evaluate_previous_secret_alert"}


def test_leaf_patch_does_not_rebind_facade(monkeypatch):
    original = monitor.run_due_checks
    monkeypatch.setattr(leaf, "run_due_checks", lambda *a, **k: None)
    assert monitor.run_due_checks is original
