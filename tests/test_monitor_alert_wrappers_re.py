"""Track RE pins: the monitor alert evaluation wrappers live in
the monitor_alert_wrappers leaf and are re-exported by monitor.

The wrappers delegate to the alerts module, passing the monitor
facade's current dispatchers, resolved through the monitor
module object at call time. These pins lock the identity chain,
both import orders, the pickle paths, the dispatcher seam in both
directions, and empty-database round trips.
"""

import pickle
import subprocess
import sys

import alerts
import monitor
import monitor_alert_wrappers as leaf
import run_execution
import store

WRAPPERS = (
    "evaluate_alerts",
    "evaluate_freshness",
    "dispatch_ack_backfill_alerts",
    "_dispatch_ack_lifecycle_alert",
    "evaluate_acknowledgement_alerts",
)
HELPERS = ("_guard_sentence", "_row_count_alert")


def test_reexport_identity():
    for name in WRAPPERS + HELPERS:
        assert getattr(monitor, name) is getattr(leaf, name), name


def test_canonical_collaborator_identity():
    assert leaf._guard_sentence is alerts._guard_sentence
    assert leaf._row_count_alert is alerts._row_count_alert


def test_module_home():
    for name in WRAPPERS:
        assert getattr(leaf, name).__module__ == (
            "monitor_alert_wrappers"), name


def test_import_order_leaf_first():
    code = (
        "import monitor_alert_wrappers as leaf, monitor; "
        "assert monitor.evaluate_alerts is leaf.evaluate_alerts; "
        "assert monitor.evaluate_freshness is leaf.evaluate_freshness; "
        "assert monitor.evaluate_acknowledgement_alerts is "
        "leaf.evaluate_acknowledgement_alerts"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_import_order_monitor_first():
    code = (
        "import monitor, monitor_alert_wrappers as leaf; "
        "assert monitor.dispatch_ack_backfill_alerts is "
        "leaf.dispatch_ack_backfill_alerts; "
        "assert monitor._dispatch_ack_lifecycle_alert is "
        "leaf._dispatch_ack_lifecycle_alert"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in WRAPPERS:
        fn = getattr(leaf, name)
        assert pickle.loads(pickle.dumps(fn)) is fn, name


def test_old_path_pickle_resolves_through_reexport():
    for name in WRAPPERS:
        blob = ("cmonitor\n%s\n." % name).encode()
        assert pickle.loads(blob) is getattr(leaf, name), name


def test_dispatcher_seam_reads_monitor_globals(monkeypatch):
    seen = {}

    def recorder(db_path, dataset, result, run_id,
                 dispatch_webhook, dispatch_email_alert):
        seen["webhook"] = dispatch_webhook
        seen["email"] = dispatch_email_alert
        return "recorded"

    monkeypatch.setattr(alerts, "evaluate_alerts", recorder)
    out = monitor.evaluate_alerts("db", "ds", "res", 1)
    assert out == "recorded"
    assert seen["webhook"] is monitor.dispatch_webhook
    assert seen["email"] is monitor.dispatch_email_alert

    def sentinel_webhook(*args, **kwargs):
        raise AssertionError("not called by the recorder")

    monkeypatch.setattr(monitor, "dispatch_webhook", sentinel_webhook)
    monitor.evaluate_alerts("db", "ds", "res", 2)
    assert seen["webhook"] is sentinel_webhook
    assert seen["email"] is monitor.dispatch_email_alert


def test_wrapper_patch_asymmetry_and_resolver(monkeypatch):
    def sentinel(*args, **kwargs):
        return "sentinel"

    monkeypatch.setattr(monitor, "evaluate_alerts", sentinel)
    # The leaf body is untouched by a facade patch, and the
    # run_execution resolver reads monitor globals, so it sees it.
    assert leaf.evaluate_alerts is not sentinel
    assert run_execution.evaluate_alerts_resolver() is sentinel
    monkeypatch.undo()
    assert run_execution.evaluate_alerts_resolver() is (
        leaf.evaluate_alerts)


def test_acknowledgement_alerts_round_trip(tmp_path):
    db_path = str(tmp_path / "re.db")
    store.init_db(db_path)
    assert monitor.evaluate_acknowledgement_alerts(db_path) == []
    assert leaf.evaluate_acknowledgement_alerts(db_path) == []


def test_freshness_round_trip(tmp_path):
    db_path = str(tmp_path / "re.db")
    store.init_db(db_path)
    assert monitor.evaluate_freshness(db_path) == []
    assert leaf.evaluate_freshness(db_path) == []
