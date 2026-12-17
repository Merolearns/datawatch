"""Track CL: breaker decay, mail breaker reset, persisted
hourly webhook caps.

Failures older than one hour stop counting toward the
consecutive threshold for both breakers, an operator can
reset the mail breaker from the ops page with an audit
row, and the hourly webhook caps survive a restart.
"""

import sqlite3
import time

import pytest

import mailer
import monitor
import webhook_hourly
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


def _age_webhook_failures(db, dataset_id, seconds):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET last_failure_at = ? "
            "WHERE dataset_id = ?",
            (time.time() - seconds, dataset_id))


def _age_mail_failures(db, seconds):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE mail_circuit SET last_failure_at = ? "
            "WHERE id = 1", (time.time() - seconds,))


def test_webhook_breaker_failures_decay_after_an_hour(
        client, db, monkeypatch):
    dataset = _dataset(db)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 500)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES - 1):
        assert not monitor.dispatch_webhook(
            db, dataset, alert)["ok"]
    # The stored failures are now older than an hour, so
    # the next failure starts a fresh count instead of
    # opening the breaker.
    _age_webhook_failures(
        db, dataset["id"],
        monitor.WEBHOOK_CIRCUIT_DECAY_SECONDS + 1)
    assert not monitor.dispatch_webhook(
        db, dataset, alert)["ok"]
    with sqlite3.connect(db) as conn:
        failures, open_until = conn.execute(
            "SELECT failures, open_until FROM "
            "webhook_circuit WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()
    assert failures == 1
    assert open_until <= time.time()
    # Dispatch still attempts: no pause.
    sent_before = len(posts)
    assert not monitor.dispatch_webhook(
        db, dataset, alert)["ok"]
    # Two attempts inside one delivery.
    assert len(posts) == sent_before + 2


def test_webhook_breaker_failures_inside_the_hour_open(
        client, db, monkeypatch):
    dataset = _dataset(db)
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 500)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES - 1):
        assert not monitor.dispatch_webhook(
            db, dataset, alert)["ok"]
    # Just inside the decay window the count still
    # accumulates and the fifth failure opens the breaker.
    _age_webhook_failures(
        db, dataset["id"],
        monitor.WEBHOOK_CIRCUIT_DECAY_SECONDS - 60)
    assert not monitor.dispatch_webhook(
        db, dataset, alert)["ok"]
    blocked = monitor.dispatch_webhook(db, dataset, alert)
    assert blocked["error_type"] == "circuit_open"
    assert blocked["attempts"] == 0


def test_mail_breaker_failures_decay_after_an_hour(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 500)
    for _ in range(mailer.CIRCUIT_FAILURES - 1):
        assert mailer.send_now("x@y.example", "s", "t") is False
    _age_mail_failures(
        db, mailer.CIRCUIT_DECAY_SECONDS + 1)
    assert mailer.send_now("x@y.example", "s", "t") is False
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["failures"] == 1
    # Still sending attempts, not paused.
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == mailer.CIRCUIT_FAILURES + 1


def test_mail_breaker_operator_reset_audited(
        app, client, db, monkeypatch):
    _mail_env(monkeypatch)
    status = {"code": 500}
    calls = []

    def post(*a, **k):
        calls.append(1)
        return status["code"]

    monkeypatch.setattr(mailer, "_post_json", post)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now("x@y.example", "s", "t") is False
    assert mailer.circuit_state()["open"] is True
    # A non-admin cannot reset it, and it stays open.
    refused = client.post("/admin/ops/reset-mail-circuit")
    assert refused.status_code == 404
    assert mailer.circuit_state()["open"] is True
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 "
            "WHERE username = 'owner'")
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "Mail sending: paused until" in page
    assert "does not resend dropped mail" in page
    assert "Reset mail pause" in page
    resp = client.post(
        "/admin/ops/reset-mail-circuit",
        data={"password": "password123"})
    assert resp.status_code in (302, 303)
    assert mailer.circuit_state()["open"] is False
    # Sending resumes without waiting out the pause.
    status["code"] = 200
    assert mailer.send_now("x@y.example", "s", "t") is True
    # The reset is audited with the actor, was_open only.
    events = store.list_audit_log(
        db, event_type="mail_circuit_reset")
    assert len(events) == 1
    owner = store.get_user(db, "owner")
    assert events[0]["actor_user_id"] == owner["id"]
    assert events[0]["metadata"]["was_open"] is True
    assert events[0]["metadata"]["failures_before"] == 0
    assert events[0]["metadata"]["resume_before"]


def test_webhook_hourly_cap_persists_across_restart(
        client, db, monkeypatch):
    dataset = _dataset(db)
    monkeypatch.setattr(webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 2)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 200)
    alert = {"id": 1, "rule": "r", "message": "m"}
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]
    # Restart: in-process cap state is gone, the persisted
    # hourly cap still stops dispatch with no network call.
    with monitor._webhook_guard_lock:
        monitor._webhook_hits.clear()
        monitor._webhook_global_hits.clear()
        monitor._webhook_host_hits.clear()
    blocked = monitor.dispatch_webhook(db, dataset, alert)
    assert blocked["ok"] is False
    assert blocked["error_type"] == "dataset_capped"
    assert blocked["attempts"] == 0
    assert len(posts) == 2
    # Hits older than an hour no longer count.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_hourly_guard SET ts = ?",
            (time.time() - 3601,))
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]


def test_failures_while_paused_do_not_extend_pause(
        client, db, monkeypatch):
    dataset = _dataset(db)
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 500)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        monitor.dispatch_webhook(db, dataset, alert)
    with sqlite3.connect(db) as conn:
        resume = conn.execute(
            "SELECT open_until FROM webhook_circuit "
            "WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()[0]
    # Queued deliveries failing during the pause neither
    # extend it nor count toward reopening.
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        monitor._note_webhook_outcome(
            db, dataset["id"], {"ok": False})
    with sqlite3.connect(db) as conn:
        failures, open_until = conn.execute(
            "SELECT failures, open_until FROM "
            "webhook_circuit WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()
    assert open_until == resume
    assert failures == 0
    # Same rule for the mail breaker.
    _mail_env(monkeypatch)
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        mailer.send_now("x@y.example", "s", "t")
    resume = mailer.circuit_state()["resume"]
    for _ in range(mailer.CIRCUIT_FAILURES):
        mailer._record_outcome(False)
    state = mailer.circuit_state()
    assert state["open"] is True
    assert state["resume"] == resume
    assert state["failures"] == 0


def test_reset_closed_breaker_keeps_failure_count(
        client, db, monkeypatch):
    # Repeated resets at four failures must not defeat
    # the pause: only an open breaker resets.
    _mail_env(monkeypatch)
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 500)
    for _ in range(mailer.CIRCUIT_FAILURES - 1):
        mailer.send_now("x@y.example", "s", "t")
    assert mailer.reset_circuit(actor_user_id=1) is False
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["failures"] == mailer.CIRCUIT_FAILURES - 1
    # The fifth failure still opens the breaker.
    mailer.send_now("x@y.example", "s", "t")
    assert mailer.circuit_state()["open"] is True
    events = store.list_audit_log(
        db, event_type="mail_circuit_reset")
    assert events[0]["metadata"]["was_open"] is False
    assert events[0]["metadata"]["failures_before"] == \
        mailer.CIRCUIT_FAILURES - 1


def test_mail_cap_counts_failed_attempts_after_reset(
        client, db, monkeypatch):
    # Failed attempts reserve daily-cap allowance before
    # the network call and are never refunded, so reset
    # cycles cannot generate unbounded provider attempts.
    _mail_env(monkeypatch, cap=mailer.CIRCUIT_FAILURES)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        mailer.send_now("x@y.example", "s", "t")
    assert mailer.circuit_state()["open"] is True
    assert mailer.reset_circuit(actor_user_id=1) is True
    assert mailer.circuit_state()["open"] is False
    # Cap is exhausted by the failed attempts: no more
    # network calls today.
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == mailer.CIRCUIT_FAILURES
