"""Track BV: startup honors correction, ops re-auth.

Startup judges a recorded rotation-date correction when
the environment date is older, snooze and correction ask
for the admin password again with rate-limited audited
failures, and a snooze cannot cover the final two days
before the fourteen-day cutoff without the override.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import events
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days, now=NOW):
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def _start(tmp_path, monkeypatch, **config):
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


def _env(since_days):
    return {
        "DATAWATCH_SECRET": "current-secret-value",
        "DATAWATCH_SECRET_KEY_ID": "k2027",
        "DATAWATCH_SECRET_PREVIOUS":
            "previous-secret-value",
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID": "k2026",
        "DATAWATCH_SECRET_PREVIOUS_SINCE":
            _days_ago(since_days,
                      now=datetime.now(timezone.utc)),
    }


def test_startup_judges_correction_over_old_env_date(
        tmp_path, monkeypatch):
    db = str(tmp_path / "test.db")
    # Env date 30 days old would refuse; correction to
    # 5 days ago is recorded first, as the ops page
    # would have saved it before the restart.
    ok, error = store.correct_previous_secret_since(
        db, "previous-secret-value", "k2026",
        corrected_since=_days_ago(
            5, now=datetime.now(timezone.utc)),
        reason="env date had a typo", actor_user_id=1)
    assert ok, error
    app = _start(tmp_path, monkeypatch, **_env(30))
    assert app.config["SECRET_KEY_PREVIOUS"]
    # Guard unit level: mismatch warning remains, and a
    # correction older than the env date changes nothing.
    error, warning = store.previous_secret_guard(
        "previous-secret-value", _days_ago(30), now=NOW,
        corrected_since=_days_ago(5))
    assert error == ""
    assert "corrected rotation date" in warning
    error, warning = store.previous_secret_guard(
        "previous-secret-value", _days_ago(30), now=NOW,
        corrected_since=_days_ago(40))
    assert "past the 14-day limit" in error
    # Unparseable env date with a correction judges the
    # correction instead of refusing.
    error, warning = store.previous_secret_guard(
        "previous-secret-value", "not-a-date", now=NOW,
        corrected_since=_days_ago(5))
    assert error == "" and "corrected" in warning


def test_ops_reauth_success_failure_and_limit(
        tmp_path, monkeypatch):
    app = _start(tmp_path, monkeypatch, **_env(10))
    client = _admin_client(app)
    body = client.get("/admin/ops").get_data(as_text=True)
    assert body.count("Confirm your password") == 3
    # Wrong password: refused, nothing saved, audited.
    response = client.post(
        "/admin/ops/snooze",
        data={"days": "1", "password": "wrong-password"})
    assert response.status_code == 403
    assert "not snoozed" in client.get(
        "/admin/ops").get_data(as_text=True)
    with sqlite3.connect(app.config["DB_PATH"]) as conn:
        rows = conn.execute(
            "SELECT metadata_json FROM audit_log WHERE "
            "event_type = "
            "'previous_secret_ops_reauth_failed'"
        ).fetchall()
    assert len(rows) == 1
    assert "snooze" in rows[0][0]
    assert "wrong-password" not in rows[0][0]
    # Correct password snoozes.
    response = client.post(
        "/admin/ops/snooze",
        data={"days": "1", "password": "password123"})
    assert response.status_code == 302
    # Five failures lock further checks for 15 minutes,
    # even with the right password.
    for _ in range(5):
        assert client.post(
            "/admin/ops/correct-since",
            data={"corrected_since": _days_ago(
                      9, now=datetime.now(timezone.utc)),
                  "reason": "typo",
                  "password": "wrong-password"}
        ).status_code == 403
    assert client.post(
        "/admin/ops/correct-since",
        data={"corrected_since": _days_ago(
                  9, now=datetime.now(timezone.utc)),
              "reason": "typo",
              "password": "password123"}
    ).status_code == 429


def test_snooze_cannot_cover_final_two_days(tmp_path):
    db = str(tmp_path / "test.db")
    # Age 12: a 3-day snooze covers days 12, 13, 14.
    assert store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=3, now=NOW,
        since_text=_days_ago(12)) == ""
    # A 1-day snooze at age 12 stays clear of day 13.
    assert store.snooze_previous_secret_alert(
        db, "previous-secret", "k2026", days=1, now=NOW,
        since_text=_days_ago(12)) == _days_ago(0)
    # Override in effect lifts the guard.
    assert store.snooze_previous_secret_alert(
        db, "other-secret", "k2026", days=3, now=NOW,
        since_text=_days_ago(12), override=True) != ""
    # Expired override does not.
    assert store.snooze_previous_secret_alert(
        db, "third-secret", "k2026", days=3, now=NOW,
        since_text=_days_ago(12), override=True,
        override_until=_days_ago(1)) == ""
    # Past the cutoff the final days are gone; snoozing
    # the still-daily alert is allowed again.
    assert store.snooze_previous_secret_alert(
        db, "fourth-secret", "k2026", days=1, now=NOW,
        since_text=_days_ago(20)) != ""
