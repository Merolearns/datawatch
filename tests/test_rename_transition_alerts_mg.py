"""Track MG pins: rename-transition alerts extracted from monitor.

The completion-alert pair lives in rename_transition_alerts.py.
Monitor keeps same-signature wrappers that pass its current
dispatchers, so patching monitor.dispatch_webhook,
monitor.dispatch_email_alert, or monitor.dispatch_transition_completions
still reaches the leaf exactly as before the split.
"""

import inspect
import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import monitor
import rename_transition_alerts
import run_execution
import store


def col(name, col_type="string", **kw):
    base = {
        "name": name,
        "type": col_type,
        "required": False,
        "unique": False,
        "min": None,
        "max": None,
        "pattern": None,
        "allowed": None,
    }
    base.update(kw)
    return base


CONTRACT = {
    "name": "stock",
    "columns": [
        col("location"),
        col("sku"),
        col("qty", "number"),
        col("status", allowed=["paid", "open", "void"]),
    ],
    "expected_lists": {"Locations": ["North", "South"]},
    "cross_rules": [{
        "kind": "group_count_band",
        "group_by": "location",
        "min_rows": 1,
        "max_rows": 10,
        "expected_list": "Locations",
    }],
}

RENAMED = (
    "location,sku,qty,status\n"
    "Nroth,A1,1,paid\nSouth,B1,1,paid\n"
)


def make_dataset(db):
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "stock", CONTRACT)
    return user_id, store.get_dataset(db, dataset_id)


def test_monitor_wrappers_keep_original_signatures():
    assert monitor.dispatch_transition_completions.__module__ == "monitor"
    assert monitor.evaluate_group_rename_transitions.__module__ == "monitor"
    assert list(inspect.signature(
        monitor.dispatch_transition_completions).parameters) == [
            "db_path", "completed"]
    assert list(inspect.signature(
        monitor.evaluate_group_rename_transitions).parameters) == [
            "db_path", "now"]
    leaf_dispatch = rename_transition_alerts.dispatch_transition_completions
    leaf_evaluate = rename_transition_alerts.evaluate_group_rename_transitions
    assert leaf_dispatch.__module__ == "rename_transition_alerts"
    assert leaf_evaluate.__module__ == "rename_transition_alerts"
    assert leaf_dispatch is not monitor.dispatch_transition_completions
    assert leaf_evaluate is not monitor.evaluate_group_rename_transitions


def test_leaf_imports_without_monitor():
    code = (
        "import rename_transition_alerts, sys;"
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_leaf_functions_pickle_by_leaf_path():
    for fn in (
        rename_transition_alerts.dispatch_transition_completions,
        rename_transition_alerts.evaluate_group_rename_transitions,
    ):
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_leaf_dispatch_round_trip_and_dedupe(tmp_path):
    db = str(tmp_path / "mg.db")
    _user_id, dataset = make_dataset(db)
    sent = []
    completed = [{
        "id": 41,
        "dataset_id": dataset["id"],
        "dataset_name": dataset["name"],
        "blocked": False,
        "dropped": True,
    }]
    created = rename_transition_alerts.dispatch_transition_completions(
        db, completed,
        lambda *a: sent.append(("webhook", a[2]["rule"])),
        lambda *a: sent.append(("email", a[2]["rule"])),
    )
    assert len(created) == 1
    assert created[0]["rule"] == "group_rename_transition_completed"
    assert "dropped" in created[0]["message"]
    assert sent == [
        ("webhook", "group_rename_transition_completed"),
        ("email", "group_rename_transition_completed"),
    ]
    # Same completion again: the dedupe key suppresses a second alert.
    assert rename_transition_alerts.dispatch_transition_completions(
        db, completed, lambda *a: None, lambda *a: None) == []
    # Neither dropped nor blocked: nothing to alert on.
    quiet = [dict(completed[0], id=42, blocked=False, dropped=False)]
    assert rename_transition_alerts.dispatch_transition_completions(
        db, quiet, lambda *a: None, lambda *a: None) == []
    assert rename_transition_alerts.dispatch_transition_completions(
        db, None, lambda *a: None, lambda *a: None) == []


def test_monitor_round_trip_through_patched_dispatchers(
        tmp_path, monkeypatch):
    db = str(tmp_path / "mg.db")
    user_id, dataset = make_dataset(db)
    run_id, _result = monitor.execute_run(db, dataset, RENAMED, "s.csv")
    version, error = store.accept_group_rename(
        db, dataset["id"], user_id,
        list_name="Locations", rule_index=0,
        expected="North", arrived="Nroth", run_id=run_id,
        transition_days=7,
    )
    assert error is None and version == 2
    sent = []
    monkeypatch.setattr(
        monitor, "dispatch_webhook",
        lambda *a: sent.append(("webhook", a[2]["rule"])))
    monkeypatch.setattr(
        monitor, "dispatch_email_alert",
        lambda *a: sent.append(("email", a[2]["rule"])))
    soon = datetime.now(timezone.utc) + timedelta(days=3)
    assert monitor.evaluate_group_rename_transitions(db, now=soon) == []
    later = datetime.now(timezone.utc) + timedelta(days=8)
    created = monitor.evaluate_group_rename_transitions(db, now=later)
    assert len(created) == 1
    assert created[0]["rule"] == "group_rename_transition_completed"
    assert sent == [
        ("webhook", "group_rename_transition_completed"),
        ("email", "group_rename_transition_completed"),
    ]
    assert monitor.evaluate_group_rename_transitions(db, now=later) == []


def test_patched_completion_wrapper_still_reaches_evaluate_and_resolver(
        tmp_path, monkeypatch):
    db = str(tmp_path / "mg.db")
    make_dataset(db)
    calls = []
    sentinel = object()

    def fake_completions(db_path, completed):
        calls.append(completed)
        return [sentinel]

    monkeypatch.setattr(
        monitor, "dispatch_transition_completions", fake_completions)
    assert monitor.evaluate_group_rename_transitions(db) == [sentinel]
    assert calls == [[]]
    # The run-execution resolver late-binds the same monitor global.
    assert (
        run_execution.dispatch_transition_completions_resolver()
        is fake_completions)
