"""Track J: webhook delivery log, test button, contract version diff."""

import pytest

import contract_diff
import monitor
import netguard
import recurring
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
DIRTY = "order_id,amount\n1,10\n2,-5\n"
SECRET_URL = "https://hooks.example.com/services/s3cret-token"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(
        recurring, "webhook_test_limiter", recurring.KeyRateLimiter(limit=5)
    )


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


def login(app, username="owner"):
    c = app.test_client()
    c.post("/register", data={"username": username, "password": "password123"})
    return c


@pytest.fixture
def client(app):
    return login(app)


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(url, payload, timeout=5, **kwargs):
        sent.append((url, payload))
        return fake_post.status

    fake_post.status = 200
    monkeypatch.setattr(netguard, "post_https_json", fake_post)
    return sent, fake_post


def make_dataset(db):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], "orders", CONTRACT)


# --- Delivery log recording ---


def test_alert_delivery_is_logged_without_url_or_payload(db, client, posts):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    monitor.execute_run(db, store.get_dataset(db, dataset_id), DIRTY, "d.csv")
    deliveries = store.list_webhook_deliveries(db, dataset_id)
    assert len(deliveries) == 1
    entry = deliveries[0]
    assert entry["outcome"] == "delivered" and entry["http_status"] == 200
    assert entry["is_test"] == 0 and entry["alert_id"]
    assert entry["attempts"] == 1
    # Nothing in the log row can leak the URL or message body.
    assert "s3cret" not in str(entry) and "hooks.example.com" not in str(entry)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Webhook delivery log" in page and "Delivered" in page
    assert "s3cret" not in page
    # Export carries delivery outcomes; the entries themselves hold no
    # URL or payload (the owner's saved settings are exported as entered).
    import json as _json

    export = _json.loads(client.get("/account/export").get_data(as_text=True))
    logged = export["datasets"][0]["webhook_deliveries"]
    assert len(logged) == 1 and logged[0]["outcome"] == "delivered"
    assert "s3cret" not in str(logged)


def test_failed_delivery_logs_status_and_attempts(db, client, posts):
    _sent, fake = posts
    fake.status = 500
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    monitor.execute_run(db, store.get_dataset(db, dataset_id), DIRTY, "d.csv")
    entry = store.list_webhook_deliveries(db, dataset_id)[0]
    assert entry["outcome"] == "failed" and entry["http_status"] == 500
    assert entry["attempts"] == 2


def test_network_error_logs_error_class(db, client, monkeypatch):
    def raising(url, payload, timeout=5, **kwargs):
        raise netguard.NetGuardError("refused")

    monkeypatch.setattr(netguard, "post_https_json", raising)
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    result = monitor.send_test_webhook(db, store.get_dataset(db, dataset_id))
    assert result["ok"] is False and result["error_type"] == "NetGuardError"
    entry = store.list_webhook_deliveries(db, dataset_id)[0]
    assert entry["is_test"] == 1 and entry["outcome"] == "failed"
    assert entry["error_type"] == "NetGuardError" and entry["http_status"] is None


def test_log_is_capped_per_dataset(db, client):
    dataset_id = make_dataset(db)
    for _ in range(store.WEBHOOK_LOG_KEEP_PER_DATASET + 10):
        store.record_webhook_delivery(
            db, dataset_id, None, True, "delivered", http_status=200, attempts=1
        )
    rows = store.list_webhook_deliveries(db, dataset_id, limit=1000)
    assert len(rows) == store.WEBHOOK_LOG_KEEP_PER_DATASET


def test_log_deleted_with_dataset(db, client):
    dataset_id = make_dataset(db)
    store.record_webhook_delivery(
        db, dataset_id, None, True, "delivered", http_status=200, attempts=1
    )
    user = store.get_user(db, "owner")
    assert store.delete_dataset(db, dataset_id, user["id"])
    assert store.list_webhook_deliveries(db, dataset_id) == []


# --- Test button ---


def test_test_button_success_and_payload_label(db, client, posts):
    sent, _fake = posts
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    resp = client.post(f"/datasets/{dataset_id}/webhook-test")
    assert resp.status_code == 302
    assert "webhook_test=ok" in resp.headers["Location"]
    assert len(sent) == 1
    payload = sent[0][1]
    assert payload["event"] == "webhook.test" and payload["alert"] is None
    assert "test" in payload["text"].lower()
    entry = store.list_webhook_deliveries(db, dataset_id)[0]
    assert entry["is_test"] == 1 and entry["outcome"] == "delivered"


def test_test_button_failure_and_no_url(db, client, posts):
    _sent, fake = posts
    fake.status = 404
    dataset_id = make_dataset(db)
    resp = client.post(f"/datasets/{dataset_id}/webhook-test")
    assert "webhook_test=none" in resp.headers["Location"]
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    resp = client.post(f"/datasets/{dataset_id}/webhook-test")
    assert "webhook_test=failed" in resp.headers["Location"]
    entry = store.list_webhook_deliveries(db, dataset_id)[0]
    assert entry["http_status"] == 404 and entry["outcome"] == "failed"


def test_test_button_rate_limited_and_owner_only(app, db, client, posts):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": SECRET_URL})
    for _ in range(5):
        resp = client.post(f"/datasets/{dataset_id}/webhook-test")
        assert "webhook_test=ok" in resp.headers["Location"]
    resp = client.post(f"/datasets/{dataset_id}/webhook-test")
    assert "webhook_test=limited" in resp.headers["Location"]
    other = login(app, "intruder")
    assert other.post(f"/datasets/{dataset_id}/webhook-test").status_code == 404
    anon = app.test_client()
    assert anon.post(f"/datasets/{dataset_id}/webhook-test").status_code in (302, 401)


# --- Contract version diff ---


def test_diff_matrix():
    before = {"columns": [
        {"name": "id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "min": 0, "max": 100},
        {"name": "status", "type": "string", "allowed": ["new", "paid"]},
        {"name": "note", "type": "string", "pattern": "^[a-z]+$"},
        {"name": "gone", "type": "string"},
    ]}
    after = {"columns": [
        {"name": "id", "type": "string", "required": True, "unique": False},
        {"name": "amount", "type": "number", "min": 1},
        {"name": "status", "type": "string", "allowed": ["new", "paid", "void"]},
        {"name": "note", "type": "string"},
        {"name": "fresh", "type": "date", "required": True},
    ]}
    diff = contract_diff.contract_diff(before, after)
    assert diff["added"] == ["fresh"] and diff["removed"] == ["gone"]
    changed = {entry["column"]: entry["changes"] for entry in diff["changed"]}
    assert "Type: integer to string" in changed["id"]
    assert "Unique: yes to no" in changed["id"]
    assert "Minimum: 0 to 1" in changed["amount"]
    assert "Maximum: 100 to not set" in changed["amount"]
    assert "Allowed values: new, paid to new, paid, void" in changed["status"]
    assert changed["note"] == ["Pattern: ^[a-z]+$ to not set"]


def test_diff_no_change_and_defaults():
    contract = {"columns": [{"name": "id"}]}
    same = {"columns": [{"name": "id", "type": "string",
                         "required": False, "unique": False}]}
    assert contract_diff.contract_diff(contract, same) == {
        "added": [], "removed": [], "changed": [],
        "cross_rules_added": [], "cross_rules_removed": [],
        "expected_lists_changed": [],
    }


def test_version_diff_page(app, db, client):
    dataset_id = make_dataset(db)
    user = store.get_user(db, "owner")
    new_contract = {"name": "orders", "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 1},
        {"name": "currency", "type": "string", "allowed": ["USD", "EUR"]},
    ]}
    assert store.update_dataset_contract(
        db, dataset_id, user["id"], "orders", new_contract, "add currency"
    ) == 2
    page = client.get(f"/datasets/{dataset_id}/versions/2").get_data(as_text=True)
    assert "Columns added" in page and "currency" in page
    assert "Minimum: 0 to 1" in page
    first = client.get(f"/datasets/{dataset_id}/versions/1").get_data(as_text=True)
    assert "initial version" in first
    assert client.get(f"/datasets/{dataset_id}/versions/99").status_code == 404
    other = login(app, "intruder")
    assert other.get(f"/datasets/{dataset_id}/versions/2").status_code == 404
    dataset_page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert f"/datasets/{dataset_id}/versions/2" in dataset_page
