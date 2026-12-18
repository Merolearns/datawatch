"""Track CN: half-open webhook probe, mail reset step-up,
fallback admission backfill.

When a webhook pause expires, one probe delivery proves
the endpoint; others drop until it resolves, and a failed
probe reopens the pause. Resetting the mail pause asks
for the admin password through the ops re-auth limiter.
Admissions granted while the hourly guard database was
unreachable are backfilled into it on recovery.
"""

import sqlite3
import time

import pytest

import mailer
import monitor
import webhook_hourly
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


def _open_breaker(db, dataset, monkeypatch):
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: 500)
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        result = monitor.dispatch_webhook(db, dataset, ALERT)
        assert result["ok"] is False
    assert monitor.webhook_circuit_resume(
        db, dataset["id"]) is not None


def _expire_pause(db, dataset):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET open_until = ? "
            "WHERE dataset_id = ?",
            (time.time() - 1, dataset["id"]))


def _circuit_row(db, dataset):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT failures, open_until, probe_until "
            "FROM webhook_circuit WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()


def test_probe_failure_reopens_and_others_drop(
        client, db, monkeypatch):
    dataset = _dataset(db)
    _open_breaker(db, dataset, monkeypatch)
    _expire_pause(db, dataset)
    # Another delivery holds the probe: this alert drops
    # with the probe reason and no network call.
    claim = monitor._claim_probe_persisted(db, dataset["id"])
    assert claim is not None
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 500)
    blocked = monitor.dispatch_webhook(db, dataset, ALERT)
    assert blocked["error_type"] == "circuit_probe"
    assert blocked["attempts"] == 0
    assert posts == []
    # The claim expires unresolved; the next alert is the
    # probe, and its failure reopens a full pause.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET probe_until = ? "
            "WHERE dataset_id = ?",
            (time.time() - 1, dataset["id"]))
    probe = monitor.dispatch_webhook(db, dataset, ALERT)
    assert probe["ok"] is False
    # One delivery, two attempts inside its deadline.
    assert len(posts) == 2
    row = _circuit_row(db, dataset)
    assert row[1] > time.time() + 800
    assert row[2] == 0
    blocked = monitor.dispatch_webhook(db, dataset, ALERT)
    assert blocked["error_type"] == "circuit_open"
    assert len(posts) == 2


def test_probe_success_closes_breaker(client, db, monkeypatch):
    dataset = _dataset(db)
    _open_breaker(db, dataset, monkeypatch)
    _expire_pause(db, dataset)
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: 200)
    probe = monitor.dispatch_webhook(db, dataset, ALERT)
    assert probe["ok"] is True
    assert _circuit_row(db, dataset) is None
    # General sending has resumed, not just one probe.
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True


def test_capped_probe_releases_claim(client, db, monkeypatch):
    dataset = _dataset(db)
    _open_breaker(db, dataset, monkeypatch)
    _expire_pause(db, dataset)
    monkeypatch.setattr(
        webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 0)
    blocked = monitor.dispatch_webhook(db, dataset, ALERT)
    assert blocked["error_type"] == "dataset_capped"
    # The unused claim was handed back, so the next alert
    # can probe immediately once the cap allows it.
    assert _circuit_row(db, dataset)[2] == 0
    monkeypatch.setattr(
        webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 120)
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: 200)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True


def test_mail_reset_requires_step_up_password(
        client, db, monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv(
        "DATAWATCH_MAIL_FROM", "DataWatch <a@example.com>")
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now("x@y.example", "s", "t") is False
    assert mailer.circuit_state()["open"] is True
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 "
            "WHERE username = 'owner'")
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "Reset mail pause" in page
    assert 'name="password"' in page
    # Wrong password: nothing resets, failure audited by
    # the shared re-auth limiter.
    refused = client.post(
        "/admin/ops/reset-mail-circuit",
        data={"password": "wrong-password"})
    assert refused.status_code == 403
    assert mailer.circuit_state()["open"] is True
    # Correct password resets through the same limiter.
    resp = client.post(
        "/admin/ops/reset-mail-circuit",
        data={"password": "password123"})
    assert resp.status_code in (302, 303)
    assert mailer.circuit_state()["open"] is False


def test_fallback_admissions_backfilled_on_recovery(
        client, db, monkeypatch):
    dataset = _dataset(db)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 200)
    # Hourly guard database unreachable: the in-process
    # fallback admits, and remembers the admission.
    real_conn = webhook_hourly_store._hourly_guard_conn

    def down(db_path):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", down)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert len(monitor._webhook_pending_backfill[db]) == 1
    # Recovery: the fallback admission is backfilled
    # before counting, so a cap of one already stops the
    # next dispatch with no network call.
    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", real_conn)
    monkeypatch.setattr(
        webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 1)
    blocked = monitor.dispatch_webhook(db, dataset, ALERT)
    assert blocked["error_type"] == "dataset_capped"
    assert len(posts) == 1
    assert not monitor._webhook_pending_backfill.get(db)
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT COUNT(*) FROM webhook_hourly_guard "
            "WHERE scope = 'dataset'").fetchone()[0]
    assert rows == 1


def test_stale_outcomes_cannot_steal_probe(
        client, db, monkeypatch):
    dataset = _dataset(db)
    _open_breaker(db, dataset, monkeypatch)
    _expire_pause(db, dataset)
    claim = monitor._claim_probe_persisted(db, dataset["id"])
    assert claim is not None
    # Stale queued success does not close the breaker
    # while a successor probe owns it.
    monitor._note_webhook_outcome(
        db, dataset["id"], {"ok": True})
    row = _circuit_row(db, dataset)
    assert row is not None and row[2] == claim
    # Stale queued failure does not reopen or clear the
    # successor claim either.
    monitor._note_webhook_outcome(
        db, dataset["id"], {"ok": False})
    row = _circuit_row(db, dataset)
    assert row[1] < time.time()
    assert row[2] == claim
    # The owning probe failure reopens.
    monitor._note_webhook_outcome(
        db, dataset["id"], {"ok": False},
        probe_claim=("db", claim))
    row = _circuit_row(db, dataset)
    assert row[1] > time.time() + 800
    assert row[2] == 0
