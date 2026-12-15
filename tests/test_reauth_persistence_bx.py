"""Track BX: re-auth limiter persistence.

Step-up password failures live in the database, so a
restart cannot reset the limit, and rows past the
fifteen-minute window are purged. A failed or locked
check hands the form back with its values kept and the
password blank. An override expiring during a snooze
that covers the final days lets the alert resume.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import events
import monitor
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days, now=NOW):
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def _start(tmp_path, monkeypatch, since_days=10):
    for name in ("DATAWATCH_SECRET",
                 "DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS_SINCE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
                 "DATAWATCH_OPS_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "DATAWATCH_SECRET", "current-secret-value")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS",
        "previous-secret-value")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "k2026")
    monkeypatch.setenv(
        "DATAWATCH_SECRET_PREVIOUS_SINCE",
        _days_ago(
            since_days,
            now=datetime.now(timezone.utc)))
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


def test_limiter_persists_and_purges(tmp_path):
    db = str(tmp_path / "test.db")
    for _ in range(store.OPS_REAUTH_LIMIT):
        store.record_ops_reauth_failure(db, 7, now=NOW)
    assert store.ops_reauth_locked(db, 7, now=NOW)
    # Extra failures while locked do not extend it.
    store.record_ops_reauth_failure(
        db, 7, now=NOW + timedelta(minutes=10))
    later = NOW + timedelta(minutes=16)
    assert not store.ops_reauth_locked(db, 7, now=later)
    # Rows past the window were purged by the check.
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures"
        ).fetchone()[0]
    assert count == 0
    # A different admin has a separate limit, and a
    # success reset clears only that admin.
    for _ in range(store.OPS_REAUTH_LIMIT):
        store.record_ops_reauth_failure(db, 8, now=NOW)
    assert store.ops_reauth_locked(db, 8, now=NOW)
    store.reset_ops_reauth_failures(db, 8)
    assert not store.ops_reauth_locked(db, 8, now=NOW)


def test_lockout_survives_restart_and_keeps_values(
        tmp_path, monkeypatch):
    app = _start(tmp_path, monkeypatch)
    client = _admin_client(app)
    for _ in range(5):
        response = client.post(
            "/admin/ops/snooze",
            data={"days": "3", "password": "wrong-pass"})
        assert response.status_code == 403
        body = response.get_data(as_text=True)
        # Snooze length kept, password never echoed.
        assert 'value="3" checked' in body
        assert "wrong-pass" not in body
        assert "entries are kept" in body
    # A fresh app instance on the same database (a
    # restart) is still locked, even with the right
    # password, and the correction values ride back.
    app2 = _start(tmp_path, monkeypatch)
    client2 = app2.test_client()
    app2.config["TESTING"] = True
    app2.config["WTF_CSRF_ENABLED"] = False
    client2.post(
        "/login",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    response = client2.post(
        "/admin/ops/correct-since",
        data={"corrected_since": "2026-12-01",
              "reason": "typo <b>here</b>",
              "password": "password123"})
    assert response.status_code == 429
    body = response.get_data(as_text=True)
    assert 'value="2026-12-01"' in body
    assert "typo &lt;b&gt;here&lt;/b&gt;" in body
    assert "password123" not in body


def test_override_expiry_mid_snooze_resumes_alert(
        tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    sent = []
    monkeypatch.setattr(
        monitor, "_deliver_webhook",
        lambda url, payload, **kwargs: sent.append(payload)
        or {"ok": True, "http_status": 200,
            "error_type": None, "attempts": 1})
    # Age thirteen days: a snooze covering today covers
    # the final days, allowed only with the override.
    until = store.snooze_previous_secret_alert(
        db, "previous-secret-value", "k2026", days=3,
        actor_user_id=1, now=NOW,
        since_text=_days_ago(13), override=True,
        override_until=_days_ago(-7))
    assert until
    env = {
        "DATAWATCH_SECRET_PREVIOUS":
            "previous-secret-value",
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "k2026",
        "DATAWATCH_SECRET_PREVIOUS_SINCE": _days_ago(13),
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE": "1",
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL":
            _days_ago(-7),
        "DATAWATCH_OPS_WEBHOOK_URL":
            "https://hooks.example.test/ops",
    }
    # Override still in effect: snooze silences today.
    assert monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=env) is None
    assert sent == []
    # Override expired yesterday, snooze still covering
    # today: the alert resumes and says why.
    env["DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL"] = \
        _days_ago(1)
    result = monitor.evaluate_previous_secret_alert(
        db, now=NOW, environ=env)
    assert result["ok"]
    assert len(sent) == 1
    assert "no longer applies" in sent[0]["text"]
    assert "override expired after" in sent[0]["text"]
