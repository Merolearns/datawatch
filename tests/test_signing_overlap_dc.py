"""Track DC: signing rotation overlap and step-up.

Rotation can keep the previous secret signing beside
the new one for an owner-chosen window; the header
carries both v1 signatures and a receiver holding
either secret verifies. The overlap expires on
schedule or ends early, both audited. Rotating,
ending the overlap, and revoking ask for the account
password through the ops re-auth limiter machinery in
its own pool.
"""

import hashlib
import hmac
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest

import monitor
import netguard
import recurring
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
PASSWORD = "password123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-dc")
    monitor._reset_webhook_guards()
    recurring.webhook_signing_limiter._hits.clear()
    yield
    monitor._reset_webhook_guards()
    recurring.webhook_signing_limiter._hits.clear()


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
        "username": "owner", "password": PASSWORD})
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
            "headers": dict(extra_headers or {}),
            "body": body_bytes,
        })
        return 200

    monkeypatch.setattr(netguard, "post_https_json", fake)
    return sent


def _offered(sent):
    return [part.strip() for part in
            sent["headers"]["X-DataWatch-Signature"]
            .split(",")]


def _verifies(secret, sent):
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
    return any(hmac.compare_digest(expected, item)
               for item in _offered(sent))


def _audit_events(db, event_type):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE event_type = ?",
            (event_type,)).fetchone()[0]


def test_dual_signature_during_overlap(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new",
        overlap_seconds=86400)
    status = store.webhook_signing_status(
        db, dataset["id"])
    assert status["overlap_active"] is True
    assert status["previous_fingerprint"] == \
        store.signing_secret_fingerprint("whsec_old")
    assert status["overlap_until"]
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert len(_offered(sent[0])) == 2
    assert _verifies("whsec_new", sent[0])
    assert _verifies("whsec_old", sent[0])
    assert _audit_events(
        db, "webhook_signing_overlap_started") == 1
    # Test deliveries carry both signatures too.
    assert monitor.send_test_webhook(db, dataset)["ok"]
    assert len(_offered(sent[1])) == 2
    page = client.get(
        f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert "rotation overlap is running" in page
    assert "End overlap now" in page
    assert "whsec_old" not in page
    assert "whsec_new" not in page


def test_overlap_expires_and_previous_is_cleared(
        client, db, monkeypatch):
    dataset = _dataset(db)
    t0 = datetime(2026, 12, 15, tzinfo=timezone.utc)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old", now=t0)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new",
        overlap_seconds=3600, now=t0)
    later = t0 + timedelta(seconds=3601)
    assert store.get_webhook_signing_secrets(
        db, dataset["id"], now=later) == ["whsec_new"]
    status = store.webhook_signing_status(
        db, dataset["id"], now=later)
    assert status["overlap_active"] is False
    assert status["previous_fingerprint"] is None
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT previous_secret_enc, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?",
            (dataset["id"],)).fetchone()
    assert row == (None, None)
    # Expiry audits once, however often it is read.
    store.webhook_signing_status(
        db, dataset["id"], now=later)
    assert _audit_events(
        db, "webhook_signing_overlap_expired") == 1
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert len(_offered(sent[0])) == 1
    assert _verifies("whsec_new", sent[0])
    assert not _verifies("whsec_old", sent[0])


def test_end_overlap_early_with_step_up(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new",
        overlap_seconds=604800)
    url = (f"/datasets/{dataset['id']}"
           "/webhook-signing/end-overlap")
    refused = client.post(
        url, data={"password": "wrong-password"})
    assert refused.status_code == 403
    assert store.webhook_signing_status(
        db, dataset["id"])["overlap_active"] is True
    resp = client.post(url, data={"password": PASSWORD})
    assert resp.status_code == 302
    status = store.webhook_signing_status(
        db, dataset["id"])
    assert status["overlap_active"] is False
    assert _audit_events(
        db, "webhook_signing_overlap_ended") == 1
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert len(_offered(sent[0])) == 1
    assert _verifies("whsec_new", sent[0])
    assert not _verifies("whsec_old", sent[0])
    # Ending again is a harmless no-op.
    resp = client.post(url, data={"password": PASSWORD})
    assert resp.status_code == 302
    assert _audit_events(
        db, "webhook_signing_overlap_ended") == 1


def test_rotate_and_revoke_need_password(
        client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    rotate = f"/datasets/{dataset['id']}/webhook-signing"
    refused = client.post(rotate, data={
        "password": "wrong-password",
        "overlap_seconds": "0"})
    assert refused.status_code == 403
    refused_page = refused.get_data(as_text=True)
    assert "did not match" in refused_page
    # The no-overlap choice survives the refusal, so
    # a retry cannot widen it into 24 hours.
    assert 'value="0" selected' in refused_page
    assert "may have leaked" in refused_page
    assert "comma-separated" in refused_page
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) == "whsec_old"
    resp = client.post(rotate, data={
        "password": PASSWORD, "overlap_seconds": "3600"})
    assert resp.status_code == 200
    status = store.webhook_signing_status(
        db, dataset["id"])
    assert status["overlap_active"] is True
    assert status["previous_fingerprint"] == \
        store.signing_secret_fingerprint("whsec_old")
    revoke = rotate + "/revoke"
    refused = client.post(
        revoke, data={"password": "wrong-password"})
    assert refused.status_code == 403
    assert store.webhook_signing_status(
        db, dataset["id"]) is not None
    resp = client.post(revoke, data={"password": PASSWORD})
    assert resp.status_code == 302
    assert store.webhook_signing_status(
        db, dataset["id"]) is None
    assert _audit_events(
        db, "webhook_signing_step_up_failed") == 2


def test_step_up_lock_stays_in_signing_pool(client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    revoke = (f"/datasets/{dataset['id']}"
              "/webhook-signing/revoke")
    for _ in range(store.OPS_REAUTH_LIMIT):
        resp = client.post(
            revoke, data={"password": "wrong-password"})
        assert resp.status_code == 403
    locked = client.post(
        revoke, data={"password": PASSWORD})
    assert locked.status_code == 429
    assert locked.headers.get("Retry-After") == "900"
    assert store.webhook_signing_status(
        db, dataset["id"]) is not None
    user = store.get_user(db, "owner")
    # The ops pool is untouched by signing failures.
    assert store.ops_reauth_locked(db, user["id"]) is False
    assert store.ops_reauth_failures_in_window(
        db, user["id"])[0] == 0
    assert store.ops_reauth_locked(
        db, user["id"], pool="webhook_signing") is True


def test_invalid_overlap_choice_changes_nothing(
        client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    resp = client.post(
        f"/datasets/{dataset['id']}/webhook-signing",
        data={"password": PASSWORD,
              "overlap_seconds": "12345"})
    assert resp.status_code == 400
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) == "whsec_old"
    with pytest.raises(ValueError):
        store.set_webhook_signing_secret(
            db, dataset["id"], "whsec_new",
            overlap_seconds=12345)


def test_unusable_previous_is_not_carried_into_overlap(
        client, db, monkeypatch):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    monkeypatch.setenv(
        "DATAWATCH_SECRET", "a-different-server-secret")
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new",
        overlap_seconds=86400)
    status = store.webhook_signing_status(
        db, dataset["id"])
    assert status["overlap_active"] is False
    assert status["usable"] is True
    sent = _capture(monkeypatch)
    assert monitor.dispatch_webhook(
        db, dataset, ALERT)["ok"] is True
    assert len(_offered(sent[0])) == 1
    assert _verifies("whsec_new", sent[0])


def test_docs_and_page_describe_overlap(client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    docs = client.get("/api-docs").get_data(as_text=True)
    assert "both" in docs
    assert "comma-separated" in docs
    assert "either signature" in docs
    assert "24 hours" in docs
    page = client.get(
        f"/datasets/{dataset['id']}").get_data(as_text=True)
    assert 'name="overlap_seconds"' in page
    assert 'value="604800"' in page
    assert page.count('name="password"') >= 2
    assert "Your account password" in page


def test_concurrent_transitions_refuse_the_loser(
        client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    seen = store.webhook_signing_status(
        db, dataset["id"])["fingerprint"]
    # First rotation wins.
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_winner",
        overlap_seconds=3600,
        expected_fingerprint=seen)
    # A second rotation holding the stale fingerprint
    # refuses instead of overwriting the winner.
    with pytest.raises(store.SigningStateChanged):
        store.set_webhook_signing_secret(
            db, dataset["id"], "whsec_loser",
            expected_fingerprint=seen)
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) == "whsec_winner"
    # A revoke holding the stale fingerprint refuses
    # instead of deleting the winner.
    with pytest.raises(store.SigningStateChanged):
        store.revoke_webhook_signing_secret(
            db, dataset["id"],
            expected_fingerprint=seen)
    assert store.get_webhook_signing_secret(
        db, dataset["id"]) == "whsec_winner"
    # End-overlap holding a stale window refuses and
    # leaves the live overlap signing.
    with pytest.raises(store.SigningStateChanged):
        store.end_webhook_signing_overlap(
            db, dataset["id"],
            expected_overlap_until="2000-01-01")
    assert store.webhook_signing_status(
        db, dataset["id"])["overlap_active"] is True


def test_lock_does_not_extend_or_flood_audit(
        client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    revoke = (f"/datasets/{dataset['id']}"
              "/webhook-signing/revoke")
    for _ in range(store.OPS_REAUTH_LIMIT):
        client.post(
            revoke, data={"password": "wrong-password"})
    user = store.get_user(db, "owner")
    failures, unlock = store.ops_reauth_failures_in_window(
        db, user["id"], pool="webhook_signing")
    assert failures == store.OPS_REAUTH_LIMIT
    for _ in range(3):
        resp = client.post(
            revoke, data={"password": PASSWORD})
        assert resp.status_code == 429
    failures_after, unlock_after = \
        store.ops_reauth_failures_in_window(
            db, user["id"], pool="webhook_signing")
    assert failures_after == failures
    assert unlock_after == unlock
    assert _audit_events(
        db, "webhook_signing_step_up_failed") == \
        store.OPS_REAUTH_LIMIT


def test_ops_failures_do_not_lock_signing(client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    user = store.get_user(db, "owner")
    for _ in range(store.OPS_REAUTH_LIMIT):
        store.record_ops_reauth_failure(
            db, user["id"], ip_key="ops-ip")
    assert store.ops_reauth_locked(db, user["id"]) is True
    resp = client.post(
        f"/datasets/{dataset['id']}"
        "/webhook-signing/revoke",
        data={"password": PASSWORD})
    assert resp.status_code == 302
    assert store.webhook_signing_status(
        db, dataset["id"]) is None


def test_old_schema_gains_overlap_columns(client, db):
    dataset = _dataset(db)
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_old")
    with sqlite3.connect(db) as conn:
        for column in ("previous_secret_enc",
                       "previous_fingerprint",
                       "overlap_until"):
            conn.execute(
                "ALTER TABLE webhook_signing_secrets"
                f" DROP COLUMN {column}")
        conn.commit()
    # Status renders and signing still works on the
    # old schema; columns return lazily.
    page = client.get(f"/datasets/{dataset['id']}")
    assert page.status_code == 200
    assert store.get_webhook_signing_secrets(
        db, dataset["id"]) == ["whsec_old"]
    store.set_webhook_signing_secret(
        db, dataset["id"], "whsec_new",
        overlap_seconds=3600)
    assert store.webhook_signing_status(
        db, dataset["id"])["overlap_active"] is True
    # Fingerprints are truncated hashes, never a
    # prefix of the secret itself.
    fingerprint = store.signing_secret_fingerprint(
        "whsec_new")
    assert fingerprint == hashlib.sha256(
        b"whsec_new").hexdigest()[:12]
    assert not "whsec_new".startswith(fingerprint)
