"""Track EV: alert evaluation extracted from monitor.

Run alerts, freshness, and the acknowledgement lifecycle live in
alerts.py. Delivery stays in monitor: its wrappers keep the
original signatures and pass monitor's current dispatchers, so
patching monitor.dispatch_webhook or dispatch_email_alert still
reaches evaluation. Private helpers re-export identically.
"""

import datetime
import inspect
import pathlib

import pytest

import alerts
import monitor
import store

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}
UTC = datetime.timezone.utc


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "ev.db")
    store.init_db(path)
    user_id = store.create_user(path, "tester", "hash")
    dataset_id = store.create_dataset(path, user_id, "orders", CONTRACT)
    return path, user_id, store.get_dataset(path, dataset_id)


def _capture(monkeypatch):
    sent = []
    monkeypatch.setattr(
        monitor, "dispatch_webhook",
        lambda db_path, dataset, alert, run=None: sent.append(
            ("webhook", alert["rule"])),
    )
    monkeypatch.setattr(
        monitor, "dispatch_email_alert",
        lambda db_path, dataset, alert, run=None: sent.append(
            ("email", alert["rule"])),
    )
    return sent


def test_private_helpers_reexported_identically():
    assert monitor._guard_sentence is alerts._guard_sentence
    assert monitor._row_count_alert is alerts._row_count_alert
    for name in (
        "evaluate_alerts", "evaluate_freshness",
        "dispatch_ack_backfill_alerts",
        "_dispatch_ack_lifecycle_alert",
        "evaluate_acknowledgement_alerts",
    ):
        assert callable(getattr(monitor, name)), name
        assert callable(getattr(alerts, name)), name
    # Original public signatures are preserved on monitor.
    assert list(inspect.signature(
        monitor.evaluate_freshness).parameters) == ["db_path", "now"]
    assert list(inspect.signature(
        monitor.evaluate_alerts).parameters) == [
            "db_path", "dataset", "result", "run_id"]
    assert list(inspect.signature(
        monitor.evaluate_acknowledgement_alerts).parameters) == [
            "db_path", "now"]
    # The leaf never imports monitor, and log consumers keep the
    # monitor logger name.
    source = pathlib.Path(alerts.__file__).read_text(encoding="utf-8")
    assert "import monitor" not in source
    assert alerts.logger.name == "monitor"


def test_freshness_round_trip_through_monitor(db, monkeypatch):
    path, _user_id, dataset = db
    sent = _capture(monkeypatch)
    with store._connect(path) as conn:
        conn.execute(
            "UPDATE datasets SET created_at = ? WHERE id = ?",
            ("2026-01-01T00:00:00+00:00", dataset["id"]),
        )
    store.upsert_dataset_settings(
        path, dataset["id"],
        {"freshness_time": "09:00", "freshness_utc_offset_minutes": -300},
    )
    after = datetime.datetime(2026, 6, 10, 14, 1, tzinfo=UTC)
    created = monitor.evaluate_freshness(path, now=after)
    assert [a["rule"] for a in created] == ["freshness_missed"]
    assert sent == [
        ("webhook", "freshness_missed"),
        ("email", "freshness_missed"),
    ]
    # Deduped: a second evaluation the same day creates nothing.
    assert monitor.evaluate_freshness(path, now=after) == []


def test_evaluate_alerts_round_trip_through_monitor(db, monkeypatch):
    path, _user_id, dataset = db
    sent = _capture(monkeypatch)
    store.set_alert_rules(path, dataset["id"], 99.0, None)
    result = {
        "score": 50.0,
        "total_rows": 2,
        "summary": {"errors": 1, "warnings": 0},
    }
    created = monitor.evaluate_alerts(path, dataset, result, None)
    assert [a["rule"] for a in created] == ["score_below"]
    assert sent == [("webhook", "score_below"), ("email", "score_below")]
    # Dispatcher exceptions propagate unchanged through the wrapper.
    def boom(db_path, dataset, alert, run=None):
        raise RuntimeError("dispatch down")

    monkeypatch.setattr(monitor, "dispatch_webhook", boom)
    with pytest.raises(RuntimeError, match="dispatch down"):
        monitor.evaluate_alerts(path, dataset, result, None)


def test_ack_lifecycle_and_evaluation_through_monitor(db, monkeypatch):
    path, _user_id, dataset = db
    sent = _capture(monkeypatch)
    ack = {"dataset_id": dataset["id"], "dataset_name": "orders"}
    alert = monitor._dispatch_ack_lifecycle_alert(
        path, ack, "ack_expired", "expired", "ack-expired:1",
    )
    assert alert["rule"] == "ack_expired"
    assert sent == [("webhook", "ack_expired"), ("email", "ack_expired")]
    # No acknowledgements exist, so evaluation is a quiet no-op.
    assert monitor.evaluate_acknowledgement_alerts(path) == []
    assert monitor.dispatch_ack_backfill_alerts(
        path, dataset, [], None) == []
    # Backfill wrapper resolves monitor dispatchers at call time too.
    sent.clear()
    backfilled = [{
        "id": 7, "dataset_id": dataset["id"],
        "dataset_name": "orders", "column_name": "amount",
        "rule": "range", "ceiling": 3, "deviation_bound": None,
        "provisional_until": None,
    }]
    created = monitor.dispatch_ack_backfill_alerts(
        path, dataset, backfilled, None)
    assert [a["rule"] for a in created] == ["ack_backfilled"]
    assert sent == [
        ("webhook", "ack_backfilled"), ("email", "ack_backfilled")]
