"""Track JR pins: acknowledgement alert dispatch leaf."""

import subprocess
import sys

import ack_alert_dispatch
import ack_alert_lifecycle
import alerts
import store

NAMES = [
    "dispatch_ack_backfill_alerts",
    "_dispatch_ack_lifecycle_alert",
]


def test_identity_across_modules():
    for name in NAMES:
        assert getattr(ack_alert_lifecycle, name) is getattr(
            ack_alert_dispatch, name)
        assert getattr(alerts, name) is getattr(
            ack_alert_dispatch, name)


def test_leaf_import_without_lifecycle_alerts_or_monitor():
    code = (
        "import sys, ack_alert_dispatch;"
        "assert 'ack_alert_lifecycle' not in sys.modules;"
        "assert 'alerts' not in sys.modules;"
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _seed(tmp_path):
    path = str(tmp_path / "jr.db")
    store.init_db(path)
    user_id = store.create_user(path, "jruser", "hash")
    dataset_id = store.create_dataset(
        path, user_id, "orders",
        {"name": "orders", "columns": []})
    return path, dataset_id


def test_backfill_dispatch_round_trip_and_dedupe(tmp_path):
    path, dataset_id = _seed(tmp_path)
    sent = []
    backfilled = [{
        "id": 7, "dataset_id": dataset_id,
        "dataset_name": "orders", "column_name": "amount",
        "rule": "range", "ceiling": 3, "deviation_bound": "1.5",
        "provisional_until": "2027-01-01T00:00:00+00:00",
    }]
    created = ack_alert_dispatch.dispatch_ack_backfill_alerts(
        path, {"id": dataset_id, "name": "orders"}, backfilled, None,
        dispatch_webhook=lambda *a: sent.append(a[2]["rule"]),
        dispatch_email_alert=lambda *a: sent.append("email"),
    )
    assert [a["rule"] for a in created] == ["ack_backfilled"]
    assert "deviation bound of 1.5" in created[0]["message"]
    assert sent == ["ack_backfilled", "email"]
    again = ack_alert_dispatch.dispatch_ack_backfill_alerts(
        path, {"id": dataset_id, "name": "orders"}, backfilled, None,
        dispatch_webhook=lambda *a: sent.append("webhook"),
        dispatch_email_alert=lambda *a: sent.append("email"),
    )
    assert again == []
    assert sent == ["ack_backfilled", "email"]


def test_lifecycle_dispatch_round_trip_and_dedupe(tmp_path):
    path, dataset_id = _seed(tmp_path)
    sent = []
    ack = {"dataset_id": dataset_id, "dataset_name": "orders"}
    alert = ack_alert_dispatch._dispatch_ack_lifecycle_alert(
        path, ack, "ack_review_warning", "Review it.",
        "ack-review-warning:7:2027-01-01",
        dispatch_webhook=lambda *a: sent.append(a[2]["rule"]),
        dispatch_email_alert=lambda *a: sent.append("email"),
    )
    assert alert["rule"] == "ack_review_warning"
    assert alert["run_id"] is None
    assert sent == ["ack_review_warning", "email"]
    again = ack_alert_dispatch._dispatch_ack_lifecycle_alert(
        path, ack, "ack_review_warning", "Review it.",
        "ack-review-warning:7:2027-01-01",
        dispatch_webhook=lambda *a: sent.append("webhook"),
        dispatch_email_alert=lambda *a: sent.append("email"),
    )
    assert again is None
    assert sent == ["ack_review_warning", "email"]
