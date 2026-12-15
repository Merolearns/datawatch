"""Track CK: exact dropped counters, attempted failures, timezone.

Daily counters increment in the same path that logs each webhook
outcome, so the dataset page shows exact 7-day dropped counts by
reason even after the 50-row delivery log rolls, with the
attempted-but-failed total beside them. Counters keep 90 days
and die with the dataset. The pause resume time also shows in
the owner's timezone when one is set, with UTC stated either way.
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


def _dataset(db, name="orders"):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], name, CONTRACT)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    return dataset_id


def _record(db, dataset_id, error_type, attempts=0,
            is_test=False, outcome="failed", http_status=None):
    store.record_webhook_delivery(
        db, dataset_id, None, is_test, outcome,
        http_status=http_status, error_type=error_type,
        attempts=attempts)


def _day(days_ago):
    return (
        datetime.datetime.now(datetime.timezone.utc).date()
        - datetime.timedelta(days=days_ago)).isoformat()


def _seed_counter(db, dataset_id, days_ago, kind, count):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO webhook_delivery_counters"
            " (dataset_id, day, kind, count) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(dataset_id, day, kind)"
            " DO UPDATE SET count = count + excluded.count",
            (dataset_id, _day(days_ago), kind, count))


def _pause(db, dataset_id, seconds=600):
    resume = time.time() + seconds
    conn = monitor._circuit_conn(db)
    conn.execute(
        "INSERT INTO webhook_circuit"
        " (dataset_id, failures, open_until) VALUES (?, 0, ?)",
        (dataset_id, resume))
    conn.commit()
    conn.close()
    return resume


def test_exact_count_beyond_log_bound(db, client):
    dataset_id = _dataset(db)
    for _ in range(60):
        _record(db, dataset_id, "circuit_open")
    for _ in range(55):
        _record(db, dataset_id, "queue_full")
    with sqlite3.connect(db) as conn:
        log_rows = conn.execute(
            "SELECT COUNT(*) FROM webhook_deliveries"
            " WHERE dataset_id = ?", (dataset_id,)).fetchone()[0]
    # The log rolled to its bound; the counters did not.
    assert log_rows == store.WEBHOOK_LOG_KEEP_PER_DATASET
    assert store.webhook_dropped_counts(db, dataset_id) == {
        "circuit_open": 60, "queue_full": 55}
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "These webhook alerts were dropped" in body
    assert "At least" not in body
    assert "60 while paused after repeated failures" in body
    assert "55 because the delivery queue was full" in body
    # Fresh database: exact counting began today, inside the
    # window, and the page says earlier drops are not included.
    assert "Exact counting began during " + _day(0) in body


def test_attempted_failures_beside_drops(db, client):
    dataset_id = _dataset(db)
    _record(db, dataset_id, "circuit_open")
    _record(db, dataset_id, "circuit_open")
    _record(db, dataset_id, "TimeoutError", attempts=2)
    _record(db, dataset_id, "TimeoutError", attempts=2)
    _record(db, dataset_id, None, attempts=1, http_status=500)
    # Not counted: delivered, and a failed test send.
    _record(db, dataset_id, None, attempts=1,
            outcome="delivered", http_status=200)
    _record(db, dataset_id, "TimeoutError", attempts=2,
            is_test=True)
    summary = store.webhook_delivery_summary(db, dataset_id)
    assert summary["dropped"] == {"circuit_open": 2}
    assert summary["attempted_failed"] == 3
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "2 while paused after repeated failures" in body
    assert (
        "3 more alerts were sent in the last 7 UTC days but "
        "delivery failed after trying; those are not counted "
        "as dropped.") in body


def test_window_is_last_seven_utc_days(db, client):
    dataset_id = _dataset(db)
    _seed_counter(db, dataset_id, 6, "host_capped", 4)
    _seed_counter(db, dataset_id, 7, "host_capped", 9)
    _seed_counter(db, dataset_id, 0, "attempted_failed", 2)
    _seed_counter(db, dataset_id, 7, "attempted_failed", 5)
    summary = store.webhook_delivery_summary(db, dataset_id)
    assert summary["dropped"] == {"host_capped": 4}
    assert summary["attempted_failed"] == 2
    assert summary["window_start"] == _day(6)
    # Once counting began before the window, the disclosure
    # goes away because the counts cover the window fully.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_counter_meta SET counting_since = ?",
            (_day(30),))
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Exact counting began" not in body
    assert "4 over the hourly limit for the receiving host" \
        in body


def test_counter_retention_purge(db, client):
    dataset_id = _dataset(db)
    other_id = _dataset(db, name="returns")
    _seed_counter(db, dataset_id, 91, "queue_full", 3)
    _seed_counter(db, dataset_id, 89, "queue_full", 2)
    _seed_counter(db, other_id, 91, "queue_full", 7)
    # A new outcome prunes this dataset's old counters.
    _record(db, dataset_id, "circuit_open")
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT day, kind, count"
            " FROM webhook_delivery_counters"
            " WHERE dataset_id = ? ORDER BY day",
            (dataset_id,)).fetchall()
    assert rows == [
        (_day(89), "queue_full", 2),
        (_day(0), "circuit_open", 1)]
    # Startup init prunes every dataset, not just active ones.
    store.init_db(db)
    with sqlite3.connect(db) as conn:
        left = conn.execute(
            "SELECT COUNT(*) FROM webhook_delivery_counters"
            " WHERE dataset_id = ?", (other_id,)).fetchone()[0]
    assert left == 0


def test_delete_dataset_purges_counters(db, client):
    dataset_id = _dataset(db)
    other_id = _dataset(db, name="returns")
    _record(db, dataset_id, "circuit_open")
    _record(db, dataset_id, "TimeoutError", attempts=2)
    _record(db, other_id, "queue_full")
    user = store.get_user(db, "owner")
    assert store.delete_dataset(db, dataset_id, user["id"])
    with sqlite3.connect(db) as conn:
        gone = conn.execute(
            "SELECT COUNT(*) FROM webhook_delivery_counters"
            " WHERE dataset_id = ?", (dataset_id,)).fetchone()[0]
        kept = conn.execute(
            "SELECT COUNT(*) FROM webhook_delivery_counters"
            " WHERE dataset_id = ?", (other_id,)).fetchone()[0]
    assert gone == 0
    assert kept == 1


def test_resume_time_in_owner_timezone(db, client):
    dataset_id = _dataset(db)
    resume = _pause(db, dataset_id)
    utc_stamp = datetime.datetime.fromtimestamp(
        resume, datetime.timezone.utc)
    # No timezone set: UTC with the fallback stated.
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert utc_stamp.strftime("%Y-%m-%d %H:%M") + " UTC" in body
    assert "no timezone is set above, so UTC is shown" in body
    # Set it through the dataset page form.
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"owner_timezone": "America/Los_Angeles"})
    assert resp.status_code == 302
    assert store.get_user(db, "owner")["timezone"] == \
        "America/Los_Angeles"
    from zoneinfo import ZoneInfo
    local_stamp = utc_stamp.astimezone(
        ZoneInfo("America/Los_Angeles"))
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert (
        local_stamp.strftime("%Y-%m-%d %H:%M")
        + " America/Los_Angeles ("
        + utc_stamp.strftime("%Y-%m-%d %H:%M") + " UTC)") in body
    assert "no timezone is set" not in body
    # Blank clears back to UTC-only.
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"owner_timezone": ""})
    assert resp.status_code == 302
    assert store.get_user(db, "owner")["timezone"] is None
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "no timezone is set above, so UTC is shown" in body


def test_invalid_timezone_rejected(db, client):
    dataset_id = _dataset(db)
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"owner_timezone": "Mars/Olympus"})
    assert resp.status_code == 400
    assert "IANA name" in resp.get_data(as_text=True)
    assert store.get_user(db, "owner")["timezone"] is None
    user = store.get_user(db, "owner")
    with pytest.raises(ValueError):
        store.set_user_timezone(db, user["id"], "Not/AZone")
    assert store.format_timestamp_in_timezone(
        "2026-07-01T19:00:00+00:00",
        "America/Los_Angeles") == "2026-07-01 12:00"
    assert store.format_timestamp_in_timezone(
        "2026-07-01T19:00:00+00:00", None) is None
    assert store.format_timestamp_in_timezone(
        "2026-07-01T19:00:00+00:00", "Bogus/Zone") is None
