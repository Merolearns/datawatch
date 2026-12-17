"""Track CI: webhook queue fairness, persisted breakers, mail
cap persistence by default.

One noisy dataset cannot fill the shared webhook queue or hold
both workers; circuit breakers survive a restart because their
state lives in the app database; the mail daily cap persists in
the app database with no extra environment variable.
"""

import queue
import threading

import pytest

import mail_caps
import mailer
import monitor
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
CLEAN = "order_id,amount\n1,10\n2,20\n"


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


def _mail_env(monkeypatch, cap=100):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv(
        "DATAWATCH_MAIL_FROM", "DataWatch <a@example.com>")
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", str(cap))


def _clear_mail_process_state():
    with mailer._guard_lock:
        mailer._guard.update(
            day=None, pools={}, recipients={},
            consecutive_failures=0, open_until=0.0)


def test_fair_queue_round_robin_and_bounds():
    fair = monitor._FairWebhookQueue()
    for i in range(3):
        fair.put_nowait(("db", 1, i, "u", {}))
    fair.put_nowait(("db", 2, 99, "u", {}))
    first = fair.get()
    assert first[1] == 1
    # Dataset 1 is in flight, so dataset 2 goes next even
    # though dataset 1 queued first and has more waiting.
    second = fair.get()
    assert second[1] == 2
    fair.task_done(first)
    third = fair.get()
    assert third[1] == 1 and third[2] == 1
    fair.task_done(second)
    fair.task_done(third)
    last = fair.get()
    fair.task_done(last)
    fair.join()
    # Per-dataset queued bound: half the queue at most.
    for i in range(monitor.WEBHOOK_DATASET_QUEUE_CAP):
        fair.put_nowait(("db", 1, i, "u", {}))
    with pytest.raises(queue.Full):
        fair.put_nowait(("db", 1, 999, "u", {}))
    # Another dataset still queues.
    fair.put_nowait(("db", 2, 1, "u", {}))
    while fair.qsize():
        fair.task_done(fair.get())
    fair.join()


def test_noisy_dataset_does_not_starve_other(
        client, db, monkeypatch):
    monkeypatch.delenv("DATAWATCH_WEBHOOK_SYNC")
    noisy = _dataset(db)
    quiet = _dataset(db)
    release = threading.Event()
    delivered = []
    lock = threading.Lock()

    def deliver(url, payload, **kwargs):
        with lock:
            delivered.append(payload["dataset"]["id"])
        release.wait(5)
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", deliver)
    alert = {"id": 1, "rule": "r", "message": "m"}
    try:
        for _ in range(20):
            monitor.dispatch_webhook(db, noisy, alert)
        monitor.dispatch_webhook(db, quiet, alert)
        # The quiet dataset gets a worker while the noisy
        # dataset's deliveries are still blocked.
        deadline = threading.Event()
        for _ in range(100):
            with lock:
                if quiet["id"] in delivered:
                    break
            deadline.wait(0.05)
        with lock:
            assert quiet["id"] in delivered
            assert delivered.count(noisy["id"]) == 1
    finally:
        release.set()
        monitor._webhook_queue.join()


def test_webhook_breaker_survives_restart(
        client, db, monkeypatch):
    dataset = _dataset(db)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 500)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        assert not monitor.dispatch_webhook(
            db, dataset, alert)["ok"]
    # Restart: in-process guard state is gone, the persisted
    # breaker still stops dispatch with no network call.
    with monitor._webhook_guard_lock:
        monitor._webhook_failures.clear()
        monitor._webhook_open_until.clear()
        monitor._webhook_hits.clear()
    sent_before = len(posts)
    blocked = monitor.dispatch_webhook(db, dataset, alert)
    assert blocked["error_type"] == "circuit_open"
    assert len(posts) == sent_before


def test_webhook_url_change_resets_breaker(
        client, db, monkeypatch):
    dataset = _dataset(db)
    status = {"code": 500}
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: status["code"])
    monkeypatch.setattr(
        netguard, "resolve_public_ips", lambda host: None)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        monitor.dispatch_webhook(db, dataset, alert)
    assert monitor.dispatch_webhook(
        db, dataset, alert)["error_type"] == "circuit_open"
    resp = client.post(
        f"/datasets/{dataset['id']}/recurring-settings",
        data={"webhook_url": "https://hooks2.example.com/y"})
    assert resp.status_code in (302, 303)
    status["code"] = 200
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]


def test_mail_breaker_survives_restart(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now("x@y.example", "s", "t") is False
    _clear_mail_process_state()
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == mailer.CIRCUIT_FAILURES


def test_recipient_cap_persists_and_4xx_skips_breaker(
        client, db, monkeypatch):
    _mail_env(monkeypatch, cap=100)
    monkeypatch.setattr(mail_caps, "RECIPIENT_DAILY_CAP", 2)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 200)
    assert mailer.send_now("x@y.example", "s", "t") is True
    assert mailer.send_now("x@y.example", "s", "t") is True
    _clear_mail_process_state()
    # Recipient cap survives restart; another recipient sends.
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert mailer.send_now("z@y.example", "s", "t") is True
    # Permanent 4xx errors do not open the provider breaker.
    mailer._reset_send_guards()
    monkeypatch.setattr(mail_caps, "RECIPIENT_DAILY_CAP", 20)
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 422)
    for _ in range(mailer.CIRCUIT_FAILURES + 2):
        assert mailer.send_now(
            "a@y.example", "s", "t") is False
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 200)
    assert mailer.send_now("a@y.example", "s", "t") is True


def test_mail_cap_persists_in_app_db_by_default(
        client, db, monkeypatch):
    # No DATAWATCH_DB: create_app registered the app database,
    # so the cap persists there across a restart.
    _mail_env(monkeypatch, cap=1)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 200)
    assert mailer.send_now("x@y.example", "s", "t") is True
    assert mailer.usage() == (1, 1)
    _clear_mail_process_state()
    assert mailer.usage() == (1, 1)
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == 1
