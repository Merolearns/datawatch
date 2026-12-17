"""Track HN pins: acknowledgement lifecycle alerts leaf."""

import subprocess
import sys

import ack_alert_lifecycle
import alerts
import monitor
import store

NAMES = [
    "dispatch_ack_backfill_alerts",
    "_dispatch_ack_lifecycle_alert",
    "evaluate_acknowledgement_alerts",
]


def test_identity_across_modules():
    for name in NAMES:
        assert getattr(alerts, name) is getattr(ack_alert_lifecycle, name)


def test_leaf_import_without_alerts_or_monitor():
    code = (
        "import sys, ack_alert_lifecycle;"
        "assert 'alerts' not in sys.modules;"
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_evaluate_noop_round_trip(tmp_path):
    path = str(tmp_path / "hn.db")
    store.init_db(path)
    sent = []
    created = ack_alert_lifecycle.evaluate_acknowledgement_alerts(
        path,
        dispatch_webhook=lambda *a: sent.append(a),
        dispatch_email_alert=lambda *a: sent.append(a),
    )
    assert created == []
    assert sent == []


def test_backfill_round_trip_through_monitor(tmp_path, monkeypatch):
    path = str(tmp_path / "hn2.db")
    store.init_db(path)
    user_id = store.create_user(path, "hnuser", "hash")
    dataset_id = store.create_dataset(path, user_id, "orders",
        {"name": "orders", "columns": []})
    sent = []
    monkeypatch.setattr(
        monitor, "dispatch_webhook",
        lambda db_path, dataset, alert, run=None: sent.append(alert["rule"]),
    )
    monkeypatch.setattr(
        monitor, "dispatch_email_alert",
        lambda db_path, dataset, alert, run=None: None,
    )
    backfilled = [{
        "id": 7, "dataset_id": dataset_id,
        "dataset_name": "orders", "column_name": "amount",
        "rule": "range", "ceiling": 3, "deviation_bound": None,
        "provisional_until": None,
    }]
    created = monitor.dispatch_ack_backfill_alerts(
        path, {"id": dataset_id, "name": "orders"}, backfilled, None)
    assert [a["rule"] for a in created] == ["ack_backfilled"]
    assert sent == ["ack_backfilled"]
