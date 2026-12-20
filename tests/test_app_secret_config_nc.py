"""Track NC: previous-secret startup configuration extraction.

The rotation startup block moved from app.create_app into
app_secret_config.configure_secret_rotation. app re-exports it
as _configure_secret_rotation; startup behavior, config values,
and refusal messages are unchanged.
"""

import pickle
import subprocess
import sys
from datetime import datetime, timezone

import pytest

import app as app_module
import app_secret_config
import store
from app import create_app

ENV_NAMES = (
    "DATAWATCH_SECRET",
    "DATAWATCH_SECRET_KEY_ID",
    "DATAWATCH_SECRET_PREVIOUS",
    "DATAWATCH_SECRET_PREVIOUS_KEY_ID",
    "DATAWATCH_SECRET_PREVIOUS_SINCE",
    "DATAWATCH_SECRET_PREVIOUS_OVERRIDE",
    "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL",
    "DATAWATCH_OPS_WEBHOOK_URL",
)


def _start(tmp_path, monkeypatch, **config):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value)
    return create_app(db_path=str(tmp_path / "test.db"))


def test_reexport_identity_and_pickle():
    assert app_module._configure_secret_rotation is (
        app_secret_config.configure_secret_rotation)
    loaded = pickle.loads(pickle.dumps(
        app_secret_config.configure_secret_rotation))
    assert loaded is app_secret_config.configure_secret_rotation
    assert (app_secret_config.configure_secret_rotation.__module__
            == "app_secret_config")


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import app_secret_config\n"
        "assert 'app' not in sys.modules\n"
        "assert 'app_secret_config' in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_defaults_round_trip_and_healthz(tmp_path, monkeypatch):
    app = _start(tmp_path, monkeypatch,
                 DATAWATCH_SECRET="current-secret-value")
    assert app.config["SECRET_KEY"] == "current-secret-value"
    assert app.config["SECRET_KEY_PREVIOUS"] == ""
    assert app.config["SECRET_KEY_ID"] == store.DEFAULT_KEY_ID
    assert app.config["SECRET_KEY_PREVIOUS_ID"] == (
        store.DEFAULT_PREVIOUS_KEY_ID)
    assert app.config["SECRET_KEY_PREVIOUS_SINCE"] == ""
    assert app.config["SECRET_KEY_PREVIOUS_OVERRIDE"] is False
    assert app.config["SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL"] == ""
    assert app.config["OPS_WEBHOOK_URL"] == ""
    client = app.test_client()
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_rotation_round_trip(tmp_path, monkeypatch):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    app = _start(
        tmp_path, monkeypatch,
        DATAWATCH_SECRET="current-secret-value",
        DATAWATCH_SECRET_KEY_ID="k2027",
        DATAWATCH_SECRET_PREVIOUS="previous-secret-value",
        DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026",
        DATAWATCH_SECRET_PREVIOUS_SINCE=today)
    assert app.config["SECRET_KEY_ID"] == "k2027"
    assert app.config["SECRET_KEY_PREVIOUS"] == (
        "previous-secret-value")
    assert app.config["SECRET_KEY_PREVIOUS_ID"] == "k2026"
    assert app.config["SECRET_KEY_PREVIOUS_SINCE"] == today


def test_equal_secrets_refuse_startup(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError) as exc:
        _start(
            tmp_path, monkeypatch,
            DATAWATCH_SECRET="same-value",
            DATAWATCH_SECRET_KEY_ID="k2027",
            DATAWATCH_SECRET_PREVIOUS="same-value",
            DATAWATCH_SECRET_PREVIOUS_KEY_ID="k2026")
    assert "Refusing to start: " in str(exc.value)


def test_route_table_unchanged(tmp_path, monkeypatch):
    app = _start(tmp_path, monkeypatch,
                 DATAWATCH_SECRET="current-secret-value")
    endpoints = [rule.endpoint for rule in app.url_map.iter_rules()]
    assert len(endpoints) == 110
    assert "healthz" in endpoints
