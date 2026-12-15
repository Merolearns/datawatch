"""Track CJ: dropped alert visibility.

Dropped webhook alerts are counted by stop reason on the
dataset page, a breaker pause names its resume time, the ops
page splits mail cap usage by pool, and deleting a dataset
purges its breaker row.
"""

import datetime
import sqlite3
import time

import pytest

import mailer
import monitor
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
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
    return dataset_id


def _record(db, dataset_id, error_type, attempts=0,
            is_test=False, days_ago=0):
    store.record_webhook_delivery(
        db, dataset_id, None, is_test, "failed",
        error_type=error_type, attempts=attempts)
    if days_ago:
        when = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=days_ago)).isoformat()
        with sqlite3.connect(db) as conn:
            conn.execute(
                "UPDATE webhook_deliveries SET created_at = ?"
                " WHERE id = (SELECT MAX(id)"
                " FROM webhook_deliveries)", (when,))
            # Track CK counts from daily counters, so move the
            # counter row to the simulated day too.
            conn.execute(
                "UPDATE webhook_delivery_counters SET day = ?"
                " WHERE dataset_id = ? AND kind = ?",
                (when[:10], dataset_id, error_type))


def test_dropped_counts_by_reason(db, client):
    dataset_id = _dataset(db)
    _record(db, dataset_id, "circuit_open")
    _record(db, dataset_id, "circuit_open")
    _record(db, dataset_id, "queue_full")
    _record(db, dataset_id, "dataset_capped")
    # Not drops: attempted failure, test send, old drop.
    _record(db, dataset_id, "TimeoutError", attempts=2)
    _record(db, dataset_id, "circuit_open", is_test=True)
    _record(db, dataset_id, "host_capped", days_ago=8)
    counts = store.webhook_dropped_counts(db, dataset_id)
    assert counts == {
        "circuit_open": 2, "queue_full": 1,
        "dataset_capped": 1}
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "These webhook alerts were dropped" in body
    assert "At least" not in body
    assert "2 while paused after repeated failures" in body
    assert "1 because the delivery queue was full" in body
    assert "Dropped: paused after repeated failures" in body


def test_pause_banner_names_resume_time(db, client):
    dataset_id = _dataset(db)
    resume = time.time() + 600
    conn = monitor._circuit_conn(db)
    conn.execute(
        "INSERT INTO webhook_circuit"
        " (dataset_id, failures, open_until) VALUES (?, 0, ?)",
        (dataset_id, resume))
    conn.commit()
    conn.close()
    stamp = monitor.webhook_circuit_resume(db, dataset_id)
    assert stamp is not None
    expected = datetime.datetime.fromtimestamp(
        resume, datetime.timezone.utc).isoformat()
    assert stamp == expected
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Webhook alerts are paused" in body
    assert expected[:16].replace("T", " ") in body
    assert "dropped, not queued" in body


def test_no_pause_no_banner(db, client):
    dataset_id = _dataset(db)
    assert monitor.webhook_circuit_resume(db, dataset_id) is None
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Webhook alerts are paused" not in body
    assert "webhook alerts were dropped" not in body


def test_pool_usage_split(db, client, monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "100")
    today = datetime.datetime.now(
        datetime.timezone.utc).date().isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS mail_send_guard ("
            "day TEXT NOT NULL, pool TEXT NOT NULL, "
            "attempts INTEGER NOT NULL, "
            "PRIMARY KEY (day, pool))")
        conn.executemany(
            "INSERT INTO mail_send_guard VALUES (?, ?, ?)",
            [(today, "total", 30), (today, "alert", 12)])
    pools = mailer.pool_usage()
    assert pools["alert"] == (12, 50)
    assert pools["other"] == (18, 100)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1"
            " WHERE username = 'owner'")
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "alert 12 of 50" in body
    assert "other (verification and reset) 18 of 100" in body


def test_delete_dataset_purges_breaker_row(db, client):
    dataset_id = _dataset(db)
    conn = monitor._circuit_conn(db)
    conn.execute(
        "INSERT INTO webhook_circuit"
        " (dataset_id, failures, open_until) VALUES (?, 3, ?)",
        (dataset_id, time.time() + 600))
    conn.commit()
    conn.close()
    user = store.get_user(db, "owner")
    assert store.delete_dataset(db, dataset_id, user["id"])
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM webhook_circuit"
            " WHERE dataset_id = ?", (dataset_id,)).fetchone()
    assert row[0] == 0
