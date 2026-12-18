"""Track CY: backfill lifetime total, salted mail
idempotency key, probe header docs note.

Pruning backfill history to the last ten events never
loses the lifetime total. The mail probe idempotency
key is a salted HMAC, stable for the same incident and
mail, different under a different secret, and not the
old unsalted hash. The api docs state the recovery
test header is unauthenticated.
"""

import hashlib
import sqlite3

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
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN",
                       raising=False)
    monkeypatch.delenv("DATAWATCH_DB", raising=False)
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()
    yield
    mailer._reset_send_guards()
    monitor._reset_webhook_guards()


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={
        "username": "owner",
        "password": "password123"})
    return client


def _backfill_once(db, dataset, monkeypatch):
    real_conn = webhook_hourly_store._hourly_guard_conn

    def down(db_path):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn",
                        down)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn",
                        real_conn)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True


def test_lifetime_total_survives_prune(
        client, db, monkeypatch):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    dataset = store.get_dataset(db, dataset_id)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 "
            "WHERE username = 'owner'")
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: 200)
    for _ in range(12):
        _backfill_once(db, dataset, monkeypatch)
    assert len(monitor.webhook_backfill_history(db)) == 10
    note = monitor.last_webhook_backfill(db)
    assert note[3] == 12
    assert note[4] == 12
    page = client.get("/admin/ops").get_data(
        as_text=True)
    assert "Backfill recorded total: 12 backfill " \
        "events, 12 fallback admissions" in page
    assert "last ten events" in page
    # Ambiguous-commit retry of the same pending batch
    # is deduped by fingerprint, never counted twice.
    import time as _time
    batch = [(dataset_id, "hooks.example.com",
              _time.time())]
    for expected in (13, 13):
        monitor._webhook_pending_backfill[
            str(db)] = list(batch)
        assert monitor.dispatch_webhook(
            db, dataset, ALERT)["ok"] is True
        assert monitor.last_webhook_backfill(
            db)[3] == expected


def test_salted_idempotency_key_stable_and_secret_bound(
        monkeypatch):
    args = ("123.5", "alert", "X@Y.example", "s", "t")
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-one")
    first = mailer._probe_idempotency_key(*args)
    assert first == mailer._probe_idempotency_key(*args)
    assert first.startswith("datawatch-probe-")
    assert "x@y.example" not in first
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-two")
    assert mailer._probe_idempotency_key(*args) != first
    # Not the old unsalted hash of the same fields.
    unsalted = "datawatch-probe-" + hashlib.sha256(
        "\0".join(("123.5", "alert", "x@y.example",
                   "s", "t")).encode("utf-8")
    ).hexdigest()[:48]
    assert first != unsalted
    # A later incident with identical mail differs.
    monkeypatch.setenv("DATAWATCH_SECRET", "secret-one")
    later = mailer._probe_idempotency_key(
        "999.5", "alert", "X@Y.example", "s", "t")
    assert later != first


def test_probe_header_docs_unauthenticated(client):
    page = client.get("/api-docs").get_data(
        as_text=True)
    assert "X-DataWatch-Recovery-Test: 1" in page
    assert "unauthenticated marker only" in page
    assert "not signed" in page
