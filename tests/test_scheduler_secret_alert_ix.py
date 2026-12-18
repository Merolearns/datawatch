"""Track IX: previous-secret alert extracted from scheduler.

The overdue operator alert lives in scheduler_secret_alert;
scheduler re-exports it identically and the monitor wrapper
keeps injecting its Slack text and delivery functions. Patch
scheduler_secret_alert.evaluate_previous_secret_alert for the
implementation.
"""

import inspect
import subprocess
import sys

import pytest
from datetime import datetime, timedelta, timezone

import monitor
import scheduler
import scheduler_secret_alert
import store

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


def test_alert_reexports_identically():
    leaf = scheduler_secret_alert.evaluate_previous_secret_alert
    assert scheduler.evaluate_previous_secret_alert is leaf
    assert scheduler_secret_alert.logger.name == "monitor"
    assert scheduler_secret_alert.store is store
    # The loop receives the alert as an injected function;
    # calling the leaf directly from the loop failed hourly
    # on the missing injected arguments before track IX.
    assert "evaluate_previous_secret_alert" in inspect.signature(
        scheduler.start_scheduler).parameters


def test_leaf_imports_without_scheduler_or_monitor():
    code = (
        "import sys; import scheduler_secret_alert; "
        "assert 'scheduler' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def _env(days_ago):
    return {
        "DATAWATCH_SECRET_PREVIOUS": "previous-secret",
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "k2026",
        "DATAWATCH_SECRET_PREVIOUS_SINCE": (
            NOW - timedelta(days=days_ago)
        ).strftime("%Y-%m-%d"),
        "DATAWATCH_OPS_WEBHOOK_URL":
            "https://hooks.example.com/ops",
    }


def test_no_alert_without_config_or_within_window(db):
    sent = []

    def deliver(url, payload):
        sent.append(payload)
        return {"ok": True}

    leaf = scheduler_secret_alert
    assert leaf.evaluate_previous_secret_alert(
        db, now=NOW, environ={},
        _slack_text=str, _deliver_webhook=deliver) is None
    assert leaf.evaluate_previous_secret_alert(
        db, now=NOW, environ=_env(3),
        _slack_text=str, _deliver_webhook=deliver) is None
    assert sent == []


def test_overdue_alert_round_trip(db, monkeypatch):
    sent = []

    def fake_deliver(url, payload, **kwargs):
        sent.append((url, payload))
        return {"ok": True}

    monkeypatch.setattr(
        monitor, "_deliver_webhook", fake_deliver)
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_env(10))
    assert result["ok"] and len(sent) == 1
    url, payload = sent[0]
    assert url == "https://hooks.example.com/ops"
    assert payload["event"] == "previous_secret.overdue"
    assert payload["key_id"] == "k2026"
    assert payload["age_days"] == 10
    assert "previous-secret" not in payload["text"]
    # Same day again: the claim keeps it once a day.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_env(10)) is None
    assert len(sent) == 1



@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "ix.db")
    store.init_db(path)
    return path
