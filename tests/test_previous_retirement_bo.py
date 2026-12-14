"""Track BO: previous-secret retirement guard.

Equal current and previous secret values refuse startup.
A recorded rotation date warns after seven days and
refuses after fourteen without an explicit override.
The admin ops note shows key ids and previous-secret age,
never secret values.
"""

import logging
from datetime import datetime, timedelta, timezone

import pytest

import events
import store
from app import create_app

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _days_ago(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d")


def _start(tmp_path, monkeypatch, **config):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for name in ("DATAWATCH_SECRET",
                 "DATAWATCH_SECRET_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS",
                 "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
                 "DATAWATCH_SECRET_PREVIOUS_SINCE",
                 "DATAWATCH_SECRET_PREVIOUS_OVERRIDE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    return create_app(db_path=str(tmp_path / "test.db"))


def test_equal_secrets_refuse_startup(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError) as exc:
        _start(
            tmp_path, monkeypatch,
            DATAWATCH_SECRET="same-value",
            DATAWATCH_SECRET_KEY_ID="k2027",
            DATAWATCH_SECRET_PREVIOUS="same-value",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026")
    assert "DATAWATCH_SECRET_PREVIOUS matches" in str(
        exc.value)
    # Different values start, and the store check agrees.
    assert store.key_config_error(
        "k2027", "old", "k2026",
        current_secret="new") == ""
    assert "matches" in store.key_config_error(
        "k2027", "same", "k2026", current_secret="same")


def test_age_guard_boundaries():
    guard = store.previous_secret_guard
    # No previous secret: no error, no warning.
    assert guard("", _days_ago(30), now=NOW) == ("", "")
    # Within the window: quiet.
    assert guard("old", _days_ago(7), now=NOW) == ("", "")
    # Past seven days: warning only.
    error, warning = guard("old", _days_ago(8), now=NOW)
    assert error == "" and "8 days" in warning
    error, warning = guard("old", _days_ago(14), now=NOW)
    assert error == "" and "14 days" in warning
    # Past fourteen: refusal naming the override.
    error, warning = guard("old", _days_ago(15), now=NOW)
    assert "15 days" in error
    assert "DATAWATCH_SECRET_PREVIOUS_OVERRIDE" in error
    # Override turns refusal into the warning.
    error, warning = guard(
        "old", _days_ago(30), override=True, now=NOW)
    assert error == "" and "30 days" in warning


def test_age_guard_unknown_or_bad_date():
    guard = store.previous_secret_guard
    # No recorded date: warning asking for it.
    error, warning = guard("old", "", now=NOW)
    assert error == ""
    assert "DATAWATCH_SECRET_PREVIOUS_SINCE" in warning
    # Unparseable and future dates refuse.
    error, _ = guard("old", "last week", now=NOW)
    assert "YYYY-MM-DD" in error
    error, _ = guard("old", _days_ago(-2), now=NOW)
    assert "future" in error
    # One day of timezone grace.
    assert guard("old", _days_ago(-1), now=NOW) == ("", "")
    assert store.previous_secret_age_days(
        _days_ago(3), now=NOW) == 3
    assert store.previous_secret_age_days(
        "", now=NOW) is None


def test_startup_age_refusal_and_override(
        tmp_path, monkeypatch, caplog):
    old_date = (
        datetime.now(timezone.utc)
        - timedelta(days=20)).strftime("%Y-%m-%d")
    with pytest.raises(RuntimeError) as exc:
        _start(
            tmp_path, monkeypatch,
            DATAWATCH_SECRET="new-value",
            DATAWATCH_SECRET_KEY_ID="k2027",
            DATAWATCH_SECRET_PREVIOUS="old-value",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
            DATAWATCH_SECRET_PREVIOUS_SINCE=old_date)
    assert "20 days" in str(exc.value)
    # The override starts, with the warning logged.
    with caplog.at_level(logging.WARNING):
        _start(
            tmp_path, monkeypatch,
            DATAWATCH_SECRET="new-value",
            DATAWATCH_SECRET_KEY_ID="k2027",
            DATAWATCH_SECRET_PREVIOUS="old-value",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
            DATAWATCH_SECRET_PREVIOUS_SINCE=old_date,
            DATAWATCH_SECRET_PREVIOUS_OVERRIDE="1")
    assert "20 days" in caplog.text


def test_ops_note_admin_only_no_secrets(
        tmp_path, monkeypatch):
    since = (
        datetime.now(timezone.utc)
        - timedelta(days=3)).strftime("%Y-%m-%d")
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="previous-secret-value",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
        DATAWATCH_SECRET_PREVIOUS_SINCE=since)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    # Signed out and plain users get a 404.
    assert client.get("/admin/ops").status_code == 404
    client.post(
        "/register",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    assert client.get("/admin/ops").status_code == 404
    events.main([
        "set-admin", "--db", app.config["DB_PATH"],
        "--username", "operator"])
    response = client.get("/admin/ops")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Current key id: k2027" in body
    assert "Previous key id: k2026" in body
    assert "Previous secret age: 3 days" in body
    assert "Remove previous secret by:" in body
    assert "Status: in window" in body
    assert "values differ: yes" in body
    assert "current-secret-value" not in body
    assert "previous-secret-value" not in body
    assert response.headers["Cache-Control"] == "no-store"


def test_ops_note_no_previous(tmp_path, monkeypatch):
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value")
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
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "Current key id: current" in body
    assert "no rotation window open" in body
    assert "current-secret-value" not in body
