"""Track CR: backfill history, probe header, mail
idempotency key.

The ops page lists the last ten hourly-cap backfills.
Recovery test webhook deliveries carry a header marking
them, body unchanged. Mail probe sends carry a provider
idempotency key so a crash after acceptance cannot
duplicate the probe within the dedupe window.
"""

import sqlite3
import time

import pytest

import mailer
import monitor
import webhook_hourly_store
import netguard
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
        {"name": "amount", "type": "number",
         "required": True, "min": 0},
    ],
}
ALERT = {"id": 1, "rule": "r", "message": "m"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.delenv("DATAWATCH_DB", raising=False)
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()
    yield
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={
        "username": "owner", "password": "password123"})
    return client


def _dataset(db):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    return store.get_dataset(db, dataset_id)


def _backfill_once(db, dataset, monkeypatch):
    real_conn = webhook_hourly_store._hourly_guard_conn

    def down(db_path):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", down)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", real_conn)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True


def test_backfill_history_capped_at_ten(
        client, db, monkeypatch):
    dataset = _dataset(db)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 "
            "WHERE username = 'owner'")
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 200)
    for _ in range(12):
        _backfill_once(db, dataset, monkeypatch)
    history = monitor.webhook_backfill_history(db)
    assert len(history) == 10
    assert all(event[0] == 1 for event in history)
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "1 fallback admission written back at" in page
    assert page.count("Earlier backfill:") == 9


def test_probe_header_present_body_unchanged(
        client, db, monkeypatch):
    dataset = _dataset(db)
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 500)
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        assert monitor.dispatch_webhook(
            db, dataset, ALERT)["ok"] is False
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET open_until = ? "
            "WHERE dataset_id = ?",
            (time.time() - 1, dataset["id"]))
    seen = []

    def fake(url, payload, timeout=5, extra_headers=None,
             body_bytes=None):
        seen.append((payload, extra_headers))
        return 200

    monkeypatch.setattr(netguard, "post_https_json", fake)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    payload, headers = seen[-1]
    assert headers == {"X-DataWatch-Recovery-Test": "1"}
    assert "recovery" not in str(payload).lower()
    # Normal delivery after the probe closes carries
    # no probe header.
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert seen[-1][1] is None


def test_mail_probe_idempotency_key(db, monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv(
        "DATAWATCH_MAIL_FROM", "DataWatch <a@example.com>")
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now(
            "x@y.example", "s", "t") is False
    assert mailer.circuit_state()["open"] is True
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE mail_circuit SET open_until = ? "
            "WHERE id = 1", (time.time() - 1,))
    seen = []

    def fake(url, payload, headers, timeout):
        seen.append(headers)
        return 200

    monkeypatch.setattr(mailer, "_post_json", fake)
    assert mailer.send_now(
        "x@y.example", "s", "t") is True
    key = seen[-1].get("Idempotency-Key", "")
    assert key.startswith("datawatch-probe-")
    assert "x@y.example" not in key
    # Normal send after the probe closes carries no
    # idempotency key.
    assert mailer.send_now(
        "x@y.example", "s", "t") is True
    assert "Idempotency-Key" not in seen[-1]
