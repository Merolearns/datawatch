"""Track BT: overdue alert snooze and date correction.

The daily overdue alert can be snoozed per previous
secret, an erroneously old rotation date can be
corrected within the earliest-credible bound, and
alternating previous secrets share one combined daily
alert naming both key ids.
"""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import events
import monitor
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days, now=NOW):
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def _alert_env(**overrides):
    env = {
        "DATAWATCH_SECRET_PREVIOUS": "previous-secret",
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "k2026",
        "DATAWATCH_SECRET_PREVIOUS_SINCE": _days_ago(10),
        "DATAWATCH_OPS_WEBHOOK_URL":
            "https://hooks.example.com/ops",
    }
    env.update(overrides)
    return env


def _capture(monkeypatch):
    sent = []

    def fake_deliver(url, payload, **kwargs):
        sent.append(payload)
        return {"ok": True}

    monkeypatch.setattr(
        monitor, "_deliver_webhook", fake_deliver)
    return sent


def _audit_events(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT event_type, metadata_json FROM "
            "audit_log ORDER BY id").fetchall()


def test_snooze_window_and_audit(tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = _capture(monkeypatch)
    until = store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=3,
        actor_user_id=7, now=NOW)
    assert until == _days_ago(-2)
    assert store.previous_secret_alert_snoozed_until(
        db, "previous-secret", now=NOW) == until
    # Snoozed: no alert and no claim burned.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env()) is None
    assert sent == []
    # Still snoozed on the last day, resumes the next.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW + timedelta(days=2),
        environ=_alert_env()) is None
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW + timedelta(days=3),
        environ=_alert_env())
    assert result["ok"] and len(sent) == 1
    # Cumulative cap: 3 + 7 exceeds seven total days.
    assert store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=7,
        now=NOW) == ""
    # Invalid snooze lengths refuse.
    assert store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=2,
        now=NOW) == ""
    events_seen = _audit_events(db)
    assert events_seen[0][0] == \
        "previous_secret_alert_snoozed"
    assert json.loads(events_seen[0][1])["days"] == 3
    assert json.loads(events_seen[0][1])["total_days"] == 3
    assert "previous-secret" not in str(events_seen)


def test_snooze_does_not_move_cutoff(tmp_path):
    db = str(tmp_path / "test.db")
    store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=7, now=NOW)
    # Past fourteen days the secret still stops
    # verifying, snooze or not.
    assert store.previous_secret_for_verification(
        db, "previous-secret", _days_ago(20),
        previous_key_id="k2026", now=NOW) == ""


def test_correction_bounds(tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = _capture(monkeypatch)
    # First sighted ten days ago; the env date says
    # forty, erroneously old.
    store.record_previous_secret_sighting(
        db, "previous-secret", "k2026",
        now=NOW - timedelta(days=10))
    # Later than first sighting: refused, nothing saved.
    ok, error = store.correct_previous_secret_since(
        db, "previous-secret", "k2026",
        corrected_since=_days_ago(5),
        reason="typo in env", actor_user_id=7, now=NOW)
    assert not ok and "first sighting" in error
    assert store.corrected_previous_secret_since(
        db, "previous-secret") == ""
    # Reason required.
    ok, error = store.correct_previous_secret_since(
        db, "previous-secret", "k2026",
        corrected_since=_days_ago(10), reason=" ",
        actor_user_id=7, now=NOW)
    assert not ok and "reason" in error
    # Valid correction at the sighting bound.
    ok, error = store.correct_previous_secret_since(
        db, "previous-secret", "k2026",
        corrected_since=_days_ago(10),
        reason="env date had wrong month",
        actor_user_id=7, now=NOW)
    assert ok, error
    assert store.corrected_previous_secret_since(
        db, "previous-secret") == _days_ago(10)
    # Age now judges from the correction, not the
    # erroneously old env date: alert age is 10, and
    # verification still allowed inside fourteen days.
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW,
        environ=_alert_env(
            DATAWATCH_SECRET_PREVIOUS_SINCE=_days_ago(40)))
    assert result["ok"]
    assert sent[-1]["age_days"] == 10
    assert store.previous_secret_for_verification(
        db, "previous-secret", _days_ago(40),
        previous_key_id="k2026", now=NOW) == \
        "previous-secret"
    events_seen = _audit_events(db)
    assert events_seen[-1][0] == \
        "previous_secret_since_corrected"
    assert "wrong month" not in str(events_seen)


def test_combined_alert_names_both(tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = _capture(monkeypatch)
    # Another previous secret configured yesterday,
    # first sighted twelve days ago (alternating).
    store.record_previous_secret_sighting(
        db, "other-secret", "k2025",
        now=NOW - timedelta(days=12))
    store.record_previous_secret_sighting(
        db, "other-secret", "k2025",
        now=NOW - timedelta(days=1))
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=_alert_env())
    assert result["ok"] and len(sent) == 1
    assert sent[0]["key_ids"] == ["k2026", "k2025"]
    assert "k2026" in sent[0]["text"]
    assert "k2025" in sent[0]["text"]
    assert "other-secret" not in json.dumps(sent[0])
    # One combined alert per day: a second evaluation
    # the same day, even naming the other secret as
    # configured, stays quiet.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW,
        environ=_alert_env(
            DATAWATCH_SECRET_PREVIOUS="other-secret",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2025",
            DATAWATCH_SECRET_PREVIOUS_SINCE=_days_ago(12))
    ) is None
    assert len(sent) == 1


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


def _admin_client(app):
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
    return client


def test_ops_snooze_and_correction_forms(
        tmp_path, monkeypatch):
    since = (
        datetime.now(timezone.utc)
        - timedelta(days=10)).strftime("%Y-%m-%d")
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="previous-secret-value",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
        DATAWATCH_SECRET_PREVIOUS_SINCE=since)
    client = _admin_client(app)
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "Snooze alert" in body
    assert "Save correction" in body
    assert "not snoozed" in body
    response = client.post(
        "/admin/ops/snooze",
        data={"days": "3",
              "password": "password123"})
    assert response.status_code == 302
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "snoozed through" in body
    # Bad snooze length refuses.
    assert client.post(
        "/admin/ops/snooze",
        data={"days": "2",
              "password": "password123"}).status_code == 400
    # Correction later than first sighting (today at
    # startup) is refused with the plain bound.
    future = (
        datetime.now(timezone.utc)
        + timedelta(days=1)).strftime("%Y-%m-%d")
    response = client.post(
        "/admin/ops/correct-since",
        data={"corrected_since": future,
              "reason": "typo",
              "password": "password123"})
    assert response.status_code == 400
    # Non-admin cannot snooze.
    app.config["WTF_CSRF_ENABLED"] = False
    other = app.test_client()
    other.post(
        "/register",
        data={"username": "plainuser",
              "password": "password123"},
        follow_redirects=True)
    assert other.post(
        "/admin/ops/snooze",
        data={"days": "1"}).status_code == 404
