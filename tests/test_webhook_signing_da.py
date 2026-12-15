"""Track DA: per-dataset webhook signing.

Deliveries carry a timestamp and HMAC-SHA256 signature
over the exact body when a secret is set. The secret is
shown once, encrypted at rest, rotatable, revocable, and
never exported or logged. The recovery-test probe header
stays an unauthenticated marker.
"""

import hashlib
import hmac
import json
import sqlite3
import time

import pytest

import monitor
import netguard
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}
ALERT = {"id": 1, "rule": "r", "message": "m"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-da")
    monitor._reset_webhook_guards()
    yield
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


def _capture(monkeypatch):
    sent = []

    def fake(url, payload, timeout=5, extra_headers=None,
             body_bytes=None):
        sent.append({
            "payload": payload,
            "headers": dict(extra_headers or {}),
            "body": body_bytes,
        })
        return 200

    monkeypatch.setattr(netguard, "post_https_json", fake)
    return sent


def _verify(secret, sent):
    stamp = sent["headers"]["X-DataWatch-Timestamp"]
    assert abs(time.time() - int(stamp)) <= 300
    probe = "1" if sent["headers"].get(
        "X-DataWatch-Recovery-Test") == "1" else "0"
    material = (
        stamp + "."
        + sent["headers"]["X-DataWatch-Delivery-Id"]
        + "." + probe + ".").encode() + sent["body"]
    expected = "v1=" + hmac.new(
        secret.encode(), material,
        hashlib.sha256).hexdigest()
    return hmac.compare_digest(
        expected,
        sent["headers"]["X-DataWatch-Signature"])


def test_signed_delivery_verifies_and_body_is_exact(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_test-one")
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert _verify("whsec_test-one", sent[0])
    assert sent[0]["body"] == json.dumps(
        sent[0]["payload"]).encode("utf-8")
    assert "X-DataWatch-Recovery-Test" not in sent[0]["headers"]


def test_unsigned_without_secret_and_after_revoke(
        client, db, monkeypatch):
    dataset = _dataset(db)
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert "X-DataWatch-Signature" not in sent[0]["headers"]
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_test-two")
    assert store.revoke_webhook_signing_secret(
        db, dataset["id"]) is True
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert "X-DataWatch-Signature" not in sent[1]["headers"]
    assert store.webhook_signing_status(
        db, dataset["id"]) is None


def test_rotation_replaces_secret_at_once(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new")
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert _verify("whsec_new", sent[0])
    assert not _verify("whsec_old", sent[0])


def test_secret_encrypted_at_rest_and_not_exported(
        client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_hidden-value")
    with sqlite3.connect(db) as conn:
        stored = conn.execute(
            "SELECT secret_enc, fingerprint FROM"
            " webhook_signing_secrets WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()
    assert "whsec_hidden-value" not in stored[0]
    assert stored[1] == store.signing_secret_fingerprint(
        "whsec_hidden-value")
    user = store.get_user(db, "owner")
    export = json.dumps(
        store.export_account(db, user["id"]))
    assert "whsec_hidden-value" not in export
    assert stored[0] not in export
    page = client.get(
        f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert "whsec_hidden-value" not in page
    assert stored[1] in page


def test_generate_shows_once_then_rotate_and_revoke(
        client, db):
    dataset = _dataset(db)
    resp = client.post(
        f"/datasets/{dataset['id']}/webhook-signing")
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    assert "shown only once" in page
    marker = 'id="new-webhook-signing-secret" value="'
    raw = page.split(marker)[1].split('"')[0]
    assert raw.startswith("whsec_")
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) == raw
    again = client.get(
        f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert raw not in again
    client.post(
        f"/datasets/{dataset['id']}/webhook-signing/revoke",
        data={"password": "password123"})
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) is None


def test_test_webhook_signed_and_docs_verify_example(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_test-send")
    sent = _capture(monkeypatch)
    assert monitor.send_test_webhook(db, dataset)["ok"]
    assert _verify("whsec_test-send", sent[0])
    docs = client.get("/api-docs").get_data(as_text=True)
    assert "X-DataWatch-Signature" in docs
    assert "compare_digest" in docs
    assert "five minutes" in docs
    assert "unauthenticated" in docs


def test_unusable_secret_fails_closed(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_before-rotation")
    monkeypatch.setenv(
        "DATAWATCH_SECRET", "a-different-server-secret")
    sent = _capture(monkeypatch)
    result = monitor.dispatch_webhook(db, dataset, ALERT)
    assert result["ok"] is False
    assert result["error_type"] == "signing_unavailable"
    assert sent == []
    status = store.webhook_signing_status(db, dataset["id"])
    assert status["usable"] is False
