"""Track CP: probe log label, backfill ops note, mail
half-open probe.

Recovery test deliveries are labeled in the delivery
log and counted beside attempted failures. The last
hourly-cap backfill shows on the ops page. After a mail
pause, one probe send proves the provider; others drop
until it resolves and a provider failure reopens.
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


def _open_webhook_breaker(db, dataset, monkeypatch):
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


def test_probe_labeled_in_log_and_counts(
        client, db, monkeypatch):
    dataset = _dataset(db)
    _open_webhook_breaker(db, dataset, monkeypatch)
    # Failed probe: labeled, counted as probe_failed
    # and inside attempted_failed, not on top.
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is False
    rows = store.list_webhook_deliveries(db, dataset["id"])
    assert rows[0]["is_probe"] == 1
    assert rows[0]["outcome"] == "failed"
    assert all(r["is_probe"] == 0 for r in rows[1:])
    summary = store.webhook_delivery_summary(
        db, dataset["id"])
    assert summary["probe_failed"] == 1
    assert summary["probe_delivered"] == 0
    # 5 opening failures + the failed probe.
    assert summary["attempted_failed"] == 6
    page = client.get(
        f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert "Recovery test (real alert)" in page
    assert "Recovery test deliveries" in page
    assert "included in the sent-but-failed count" in page
    # Expire the reopened pause; successful probe is
    # labeled delivered and counted separately.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET open_until = ? "
            "WHERE dataset_id = ?",
            (time.time() - 1, dataset["id"]))
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 200)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    rows = store.list_webhook_deliveries(db, dataset["id"])
    assert rows[0]["is_probe"] == 1
    assert rows[0]["outcome"] == "delivered"
    summary = store.webhook_delivery_summary(
        db, dataset["id"])
    assert summary["probe_delivered"] == 1
    # Normal alert after recovery is not a probe.
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    rows = store.list_webhook_deliveries(db, dataset["id"])
    assert rows[0]["is_probe"] == 0


def test_backfill_note_on_ops_page(client, db, monkeypatch):
    dataset = _dataset(db)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 "
            "WHERE username = 'owner'")
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "Webhook hourly-cap backfill: none recorded" in page
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 200)
    real_conn = webhook_hourly_store._hourly_guard_conn

    def down(db_path):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", down)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", real_conn)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    note = monitor.last_webhook_backfill(db)
    assert note is not None and note[0] == 1
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "1 fallback admission written back at" in page
    assert "UTC" in page


def _mail_env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv(
        "DATAWATCH_MAIL_FROM", "DataWatch <a@example.com>")


def _open_mail_breaker(monkeypatch):
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now(
            "x@y.example", "s", "t") is False
    assert mailer.circuit_state()["open"] is True


def _expire_mail_pause(db):
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE mail_circuit SET open_until = ? "
            "WHERE id = 1", (time.time() - 1,))


def test_mail_probe_failure_reopens_and_others_drop(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    _open_mail_breaker(monkeypatch)
    _expire_mail_pause(db)
    # Another send holds the probe: this one drops with
    # no network call.
    blocked, claim = mailer._circuit_admit()
    assert blocked is None and claim is not None
    posts = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: posts.append(1) or 500)
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert posts == []
    assert mailer.circuit_state()["probe"] is True
    # Claim expires unresolved; next send is the probe
    # and its provider failure reopens a full pause.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE mail_circuit SET probe_until = ? "
            "WHERE id = 1", (time.time() - 1,))
    mailer._guard["probe_until"] = 0.0
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(posts) == 1
    state = mailer.circuit_state()
    assert state["open"] is True
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(posts) == 1


def test_mail_probe_success_and_recipient_error(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    _open_mail_breaker(monkeypatch)
    _expire_mail_pause(db)
    # Permanent recipient error: provider answered, so
    # the probe claim releases without reopening and
    # the next send probes again.
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 422)
    assert mailer.send_now("x@y.example", "s", "t") is False
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["probe"] is False
    # Successful probe closes the breaker; general
    # sending resumes, not just one send.
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 200)
    assert mailer.send_now("x@y.example", "s", "t") is True
    assert mailer.circuit_state()["open"] is False
    assert mailer.send_now("x@y.example", "s", "t") is True
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM mail_circuit").fetchone()
    assert row[0] == 0


def test_mail_capped_probe_releases_claim(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    _open_mail_breaker(monkeypatch)
    _expire_mail_pause(db)
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "0")
    posts = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: posts.append(1) or 200)
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert posts == []
    # Claim handed back: next send can probe at once.
    assert mailer.circuit_state()["probe"] is False
    monkeypatch.delenv("DATAWATCH_MAIL_DAILY_CAP")
    assert mailer.send_now("x@y.example", "s", "t") is True


def test_mail_stale_outcome_cannot_steal_probe(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    _open_mail_breaker(monkeypatch)
    _expire_mail_pause(db)
    blocked, claim = mailer._circuit_admit()
    assert blocked is None and claim is not None
    # Stale success does not close; stale provider
    # failure does not reopen or clear the claim.
    mailer._record_outcome(True)
    assert mailer.circuit_state()["probe"] is True
    mailer._record_outcome(False)
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["probe"] is True
    # Owning probe failure reopens.
    mailer._record_outcome(False, probe_claim=claim)
    assert mailer.circuit_state()["open"] is True
    # Operator reset during a probe wins: the late
    # probe failure belongs to a dead generation and
    # counts as one failure, not a reopened pause.
    _expire_mail_pause(db)
    blocked, claim = mailer._circuit_admit()
    assert blocked is None and claim is not None
    assert mailer.reset_circuit() is True
    mailer._record_outcome(False, probe_claim=claim)
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["failures"] == 1


def test_queued_probe_expired_successor_drops(
        client, db, monkeypatch):
    dataset = _dataset(db)
    _open_webhook_breaker(db, dataset, monkeypatch)
    claim = monitor._claim_probe_persisted(db, dataset["id"])
    assert claim is not None
    # Claim expires in queue and a successor takes it:
    # renewing the stale claim fails, so the worker
    # drops instead of delivering a second probe.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET probe_until = ? "
            "WHERE dataset_id = ?",
            (time.time() - 1, dataset["id"]))
    successor = monitor._claim_probe_persisted(
        db, dataset["id"])
    assert successor is not None
    assert monitor._renew_probe_claim(
        db, dataset["id"], ("db", claim)) is None
    # Still-owned expired claim renews.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE webhook_circuit SET probe_until = ? "
            "WHERE dataset_id = ?",
            (successor - 120, dataset["id"]))
    renewed = monitor._renew_probe_claim(
        db, dataset["id"], ("db", successor - 120))
    assert renewed is not None
    assert renewed[1] > time.time()


def test_mail_auth_error_probe_reopens(
        client, db, monkeypatch):
    _mail_env(monkeypatch)
    _open_mail_breaker(monkeypatch)
    _expire_mail_pause(db)
    # 401 is a provider/account failure, not a
    # recipient error: the probe reopens the pause.
    monkeypatch.setattr(
        mailer, "_post_json", lambda *a, **k: 401)
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert mailer.circuit_state()["open"] is True


def test_backfill_expired_excluded_noted(
        client, db, monkeypatch):
    dataset = _dataset(db)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 200)
    real_conn = webhook_hourly_store._hourly_guard_conn

    def down(db_path):
        raise sqlite3.OperationalError("down")

    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", down)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    # Age the pending admission past the hour and add a
    # fresh one: backfill writes one, notes one expired.
    pending = monitor._webhook_pending_backfill[db]
    pending[0] = (pending[0][0], pending[0][1],
                  time.time() - 7200)
    pending.append((dataset["id"], "hooks.example.com",
                    time.time()))
    monkeypatch.setattr(webhook_hourly_store, "_hourly_guard_conn", real_conn)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    note = monitor.last_webhook_backfill(db)
    assert note[0] == 1 and note[2] == 1
