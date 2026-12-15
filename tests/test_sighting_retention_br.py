"""Track BR: sighting retention and overdue alert.

First-sighting rows for secrets no longer configured are
purged after ninety days. Past the seven-day rotation
window the ops webhook gets one plain alert per day. An
override with no expiry escalates on the ops page after
thirty days.
"""

import json
from datetime import datetime, timedelta, timezone

import events
import monitor
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days, now=NOW):
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def _seed_sighting(db, secret, days_ago):
    store.record_previous_secret_sighting(
        db, secret, "k2026",
        now=NOW - timedelta(days=days_ago))


def test_sighting_retention_boundary(tmp_path):
    db = str(tmp_path / "test.db")
    _seed_sighting(db, "gone-91", 91)
    _seed_sighting(db, "gone-90", 90)
    _seed_sighting(db, "still-configured", 200)
    deleted = store.purge_stale_previous_secret_sightings(
        db, ["current-secret", "still-configured"], now=NOW)
    # Only the 91-day unconfigured row goes; the boundary
    # row and the configured row stay, however old.
    assert deleted == 1
    assert store.previous_secret_first_seen(
        db, "gone-91") == ""
    assert store.previous_secret_first_seen(
        db, "gone-90") == _days_ago(90)
    assert store.previous_secret_first_seen(
        db, "still-configured") == _days_ago(200)
    # A second purge the same day deletes nothing more.
    assert store.purge_stale_previous_secret_sightings(
        db, ["still-configured"], now=NOW) == 0
    # Retention runs from last configuration, not first
    # sighting: a secret first seen 200 days ago but
    # configured yesterday keeps its clock even when the
    # purge runs with it unconfigured, so a rollback
    # restoring it cannot reset the clocks.
    store.record_previous_secret_sighting(
        db, "still-configured", "k2026",
        now=NOW - timedelta(days=1))
    assert store.purge_stale_previous_secret_sightings(
        db, [], now=NOW) == 0
    assert store.previous_secret_first_seen(
        db, "still-configured") == _days_ago(200)
    # Ninety-one days after last configuration it goes.
    assert store.purge_stale_previous_secret_sightings(
        db, [], now=NOW + timedelta(days=91)) == 2


def _alert_env(**overrides):
    env = {
        "DATAWATCH_SECRET_PREVIOUS": "previous-secret-value",
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "k2026",
        "DATAWATCH_SECRET_PREVIOUS_SINCE": _days_ago(10),
        "DATAWATCH_OPS_WEBHOOK_URL":
            "https://hooks.example.test/ops",
    }
    env.update(overrides)
    return env


def test_overdue_alert_once_per_day(tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = []
    monkeypatch.setattr(
        monitor, "_deliver_webhook",
        lambda url, payload, **kwargs: sent.append((url, payload))
        or {"ok": True, "http_status": 200,
            "error_type": None, "attempts": 1})
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env())
    assert result["ok"]
    assert len(sent) == 1
    url, payload = sent[0]
    assert url == "https://hooks.example.test/ops"
    assert payload["event"] == "previous_secret.overdue"
    assert payload["age_days"] == 10
    assert payload["verifying"] is True
    assert "10 days" in payload["text"]
    # Consequence and deadline ride in the alert: basis
    # ten days ago, refusal fourteen days after that.
    assert _days_ago(-4) in payload["text"]
    assert "removal before then is the clean finish" \
        in payload["text"]
    assert "k2026" in payload["text"]
    # No secret values anywhere in the payload.
    assert "previous-secret-value" not in json.dumps(payload)
    # Same day again: claimed already, nothing sent.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env()) is None
    assert len(sent) == 1
    # Next day alerts again.
    monitor.evaluate_previous_secret_alert(
        db, now=NOW + timedelta(days=1),
        environ=_alert_env())
    assert len(sent) == 2
    assert sent[1][1]["age_days"] == 11


def test_overdue_alert_cutoff_and_quiet_cases(
        tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = []
    monkeypatch.setattr(
        monitor, "_deliver_webhook",
        lambda url, payload, **kwargs: sent.append(payload)
        or {"ok": True, "http_status": 200,
            "error_type": None, "attempts": 1})
    # In window: no alert.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW,
        environ=_alert_env(
            DATAWATCH_SECRET_PREVIOUS_SINCE=_days_ago(7))
    ) is None
    # No ops webhook: no alert and no claim burned, so
    # configuring one later the same day still alerts.
    env = _alert_env()
    del env["DATAWATCH_OPS_WEBHOOK_URL"]
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=env) is None
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env())["ok"]
    # Past the cutoff the alert says verification stopped.
    monitor.evaluate_previous_secret_alert(
        db, now=NOW + timedelta(days=1),
        environ=_alert_env(
            DATAWATCH_SECRET_PREVIOUS_SINCE=_days_ago(20)))
    assert sent[-1]["verifying"] is False
    assert "stopped verifying" in sent[-1]["text"]
    assert "removing it now breaks nothing" \
        in sent[-1]["text"]
    # No previous secret: quiet.
    env = _alert_env()
    del env["DATAWATCH_SECRET_PREVIOUS"]
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW + timedelta(days=2),
        environ=env) is None


def _start(tmp_path, monkeypatch, **config):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for name in ("DATAWATCH_SECRET",
                 "DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS_SINCE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
                 "DATAWATCH_OPS_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    return create_app(db_path=str(tmp_path / "test.db"))


def _ops_body(app):
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    events.main([
        "set-admin", "--db", app.config["DB_PATH"],
        "--username", "operator"])
    response = client.get("/admin/ops")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_override_escalation_wording(tmp_path, monkeypatch):
    since = (
        datetime.now(timezone.utc)
        - timedelta(days=45)).strftime("%Y-%m-%d")
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="previous-secret-value",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
        DATAWATCH_SECRET_PREVIOUS_SINCE=since,
        DATAWATCH_SECRET_PREVIOUS_OVERRIDE="1")
    body = _ops_body(app)
    assert "OVERRIDE LONG-RUNNING" in body
    assert "45 days" in body
    assert "no expiry" in body
    assert "previous-secret-value" not in body
    # No ops webhook configured: the page says so and
    # names the variable to set.
    assert "Overdue alerts: not configured" in body
    assert "DATAWATCH_OPS_WEBHOOK_URL" in body


def test_override_no_escalation_with_expiry_or_young(
        tmp_path, monkeypatch):
    since = (
        datetime.now(timezone.utc)
        - timedelta(days=45)).strftime("%Y-%m-%d")
    until = (
        datetime.now(timezone.utc)
        + timedelta(days=5)).strftime("%Y-%m-%d")
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="previous-secret-value",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
        DATAWATCH_SECRET_PREVIOUS_SINCE=since,
        DATAWATCH_SECRET_PREVIOUS_OVERRIDE="1",
        DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL=until)
    assert "OVERRIDE LONG-RUNNING" not in _ops_body(app)


def test_overdue_alert_failed_delivery_retries(
        tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    attempts = []

    def flaky(url, payload, **kwargs):
        attempts.append(payload)
        ok = len(attempts) > 1
        return {"ok": ok,
                "http_status": 200 if ok else 500,
                "error_type": None, "attempts": 2}

    monkeypatch.setattr(
        monitor, "_deliver_webhook", flaky)
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env())
    assert not result["ok"]
    # Claim is pending, not burned: a later tick the same
    # day retries and succeeds, same event id.
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env())
    assert result["ok"]
    assert len(attempts) == 2
    assert attempts[0]["event_id"] == \
        attempts[1]["event_id"]
    # Delivered: quiet for the rest of the day.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env()) is None
    assert len(attempts) == 2
