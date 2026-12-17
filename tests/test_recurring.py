import csv
import datetime
import io
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import pytest

import monitor
import netguard
import ingest_account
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
CLEAN = "order_id,amount\n1,10\n2,20\n"
DIRTY = 'order_id,amount\n1,10\n2,-5\n3,=HYPERLINK("x")\n\n4,7\n'
UTC = datetime.timezone.utc


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    monkeypatch.delenv("DATAWATCH_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(ingest_account, "ingest_limiter", recurring.KeyRateLimiter())
    monkeypatch.setattr(ingest_account, "account_ingest_limiter", recurring.KeyRateLimiter(limit=120))


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


def login(client, username="owner"):
    client.post("/register", data={"username": username, "password": "password123"})
    return client


@pytest.fixture
def client(app):
    return login(app.test_client())


def make_dataset(db, username="owner", contract=CONTRACT):
    user = store.get_user(db, username)
    return store.create_dataset(db, user["id"], "orders", contract)


def make_key(client):
    page = client.post("/account/api-keys", data={"name": "ci"}).get_data(as_text=True)
    return re.search(r'value="(dw_live_[^"]+)"', page).group(1)


# --- API keys ---


def test_api_key_shown_once_and_only_hash_stored(client, db):
    resp = client.post("/account/api-keys", data={"name": "nightly"})
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    key = re.search(r'value="(dw_live_[^"]+)"', resp.get_data(as_text=True)).group(1)
    assert len(key) >= len("dw_live_") + 32
    again = client.get("/account").get_data(as_text=True)
    assert key not in again and key[:12] in again and "nightly" in again
    with store._connect(db) as conn:
        row = conn.execute("SELECT key_hash, key_prefix FROM api_keys").fetchone()
    assert row["key_hash"] == store._token_key(key) and key not in tuple(row)[0]


def test_api_key_name_required_and_cap(client):
    assert client.post("/account/api-keys", data={"name": " "}).status_code == 400
    for i in range(10):
        assert (
            client.post("/account/api-keys", data={"name": f"k{i}"}).status_code == 200
        )
    resp = client.post("/account/api-keys", data={"name": "eleven"})
    assert resp.status_code == 400 and b"Revoke one first" in resp.data


def test_account_requires_login(app):
    assert app.test_client().get("/account").status_code == 302


def test_revoke_is_owner_only_and_revoked_key_fails(app, client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    key_id = store.list_api_keys(db, store.get_user(db, "owner")["id"])[0]["id"]
    other = login(app.test_client(), "intruder")
    assert other.post(f"/account/api-keys/{key_id}/revoke").status_code == 404
    assert client.post(f"/account/api-keys/{key_id}/revoke").status_code == 302
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=CLEAN,
        headers={"Authorization": f"Bearer {key}"},
    )
    assert resp.status_code == 401 and resp.json["error"]


# --- Ingest API ---


def test_ingest_raw_body_success_updates_last_used(app, client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    resp = app.test_client().post(
        f"/api/datasets/{dataset_id}/ingest",
        data=DIRTY,
        headers={"X-API-Key": key, "X-Filename": "../../etc/daily export.csv"},
        content_type="text/csv",
    )
    assert resp.status_code == 201
    body = resp.json
    assert body["dataset_id"] == dataset_id and body["passed"] is False
    assert body["total_rows"] == 4 and body["errors"] == 2
    assert {
        "column": "amount", "rule": "range", "severity": "error", "count": 1
    } in body[
        "violations_summary"
    ]
    assert body["violations_truncated"] is False
    assert body["report_url"] == f"/runs/{body['run_id']}"
    run = store.get_run(db, body["run_id"])
    assert run["source"] == "api" and run["filename"] == "daily export.csv"
    assert store.get_run_source_text(db, body["run_id"]) == DIRTY
    assert store.list_api_keys(db, run_owner(db))[0]["last_used_at"]


def run_owner(db):
    return store.get_user(db, "owner")["id"]


def test_ingest_multipart_and_form_default_content_type(client, db):
    dataset_id = make_dataset(db)
    key = make_key(client)
    headers = {"Authorization": f"Bearer {key}"}
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data={"csv_file": (io.BytesIO(CLEAN.encode()), "orders.csv")},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201 and resp.json["passed"] is True
    assert store.get_run(db, resp.json["run_id"])["filename"] == "orders.csv"
    # curl --data-binary sends a form content type; the body is still CSV.
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data=CLEAN,
        headers=headers,
        content_type="application/x-www-form-urlencoded",
    )
    assert resp.status_code == 201
    assert store.get_run(db, resp.json["run_id"])["filename"] == "api-upload.csv"


def test_ingest_auth_and_isolation(app, client, db):
    dataset_id = make_dataset(db)
    url = f"/api/datasets/{dataset_id}/ingest"
    anon = app.test_client()
    assert anon.post(url, data=CLEAN).status_code == 401
    assert (
        anon.post(url, data=CLEAN, headers={"X-API-Key": "dw_live_nope"}).status_code
        == 401
    )
    other = login(app.test_client(), "intruder")
    other_key = make_key(other)
    resp = anon.post(url, data=CLEAN, headers={"X-API-Key": other_key})
    missing = anon.post(
        "/api/datasets/9999/ingest", data=CLEAN, headers={"X-API-Key": other_key}
    )
    assert resp.status_code == missing.status_code == 404
    assert resp.json == missing.json
    intruder = store.get_user(db, "intruder")
    assert store.list_api_keys(db, intruder["id"])[0]["last_used_at"] is None


def test_ingest_bad_bodies(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    headers = {"X-API-Key": make_key(client)}
    url = f"/api/datasets/{dataset_id}/ingest"
    assert client.post(url, data="", headers=headers).status_code == 400
    assert (
        client.post(url, data="order_id,amount\n", headers=headers).status_code == 400
    )
    dup = client.post(url, data="a,a\n1,2\n", headers=headers)
    assert dup.status_code == 400 and "duplicate" in dup.json["error"]
    assert client.post(url, data=b"\xff\xfe\x00", headers=headers).status_code == 400
    huge = client.post(url, data=b"a\n" + b"x" * (5 * 1024 * 1024), headers=headers)
    assert huge.status_code == 413 and huge.is_json
    monkeypatch.setattr(ingest_account, "MAX_INGEST_BYTES", 10)
    big = client.post(url, data=CLEAN, headers=headers)
    assert big.status_code == 413 and big.is_json


def test_ingest_rate_limit_per_key(client, db, monkeypatch):
    monkeypatch.setattr(ingest_account, "ingest_limiter", recurring.KeyRateLimiter(limit=2))
    dataset_id = make_dataset(db)
    headers = {"X-API-Key": make_key(client)}
    url = f"/api/datasets/{dataset_id}/ingest"
    assert client.post(url, data=CLEAN, headers=headers).status_code == 201
    assert client.post(url, data=CLEAN, headers=headers).status_code == 201
    resp = client.post(url, data=CLEAN, headers=headers)
    assert resp.status_code == 429 and int(resp.headers["Retry-After"]) > 0


def test_rate_limiter_window_and_cap():
    limiter = recurring.KeyRateLimiter(limit=1, window=10, max_tracked=2)
    assert limiter.hit(1, now=0) is None
    assert limiter.hit(1, now=5) == 5
    assert limiter.hit(1, now=10) is None
    limiter.hit(2, now=10)
    assert limiter.hit(3, now=10) == 10
    assert limiter.hit(1, now=10) == 10
    assert len(limiter._hits) == 2
    assert limiter.hit(3, now=20) is None
    assert len(limiter._hits) == 1


def test_ingest_pattern_blocked_returns_saved_run(client, db):
    contract = {
        "name": "p",
        "columns": [{"name": "a", "type": "string", "pattern": "(a+)+$"}],
    }
    dataset_id = make_dataset(db)
    with store._connect(db) as conn:
        conn.execute("UPDATE datasets SET contract_json = ? WHERE id = ?",
                     (json.dumps(contract), dataset_id))
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data="a\nx\n",
        headers={"X-API-Key": make_key(client)},
    )
    assert resp.status_code == 201
    assert resp.json["score"] == 0.0 and resp.json["passed"] is False
    assert store.get_run(db, resp.json["run_id"]) is not None


# --- Settings and fetch-now ---


@pytest.fixture
def public_dns(monkeypatch):
    def resolve(host, port, type=None):
        ip = "10.0.0.1" if host.startswith("internal") else "93.184.216.34"
        return [(2, 1, 6, "", (ip, port))]

    monkeypatch.setattr(netguard.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(netguard.resolve_public_ips, "__defaults__", (resolve,))


def test_settings_save_masks_urls_and_clears(client, db, public_dns):
    dataset_id = make_dataset(db)
    secret = "https://hooks.example.com/services/T0/B0/topsecret"
    resp = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={
            "source_url": "https://data.example.com/export.csv?token=abc123",
            "webhook_url": secret,
            "freshness_time": "09:30",
            "freshness_utc_offset_minutes": "-300",
            "row_count_change_pct": "25",
        },
    )
    assert resp.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["webhook_url"] == secret
    assert settings["freshness_utc_offset_minutes"] == -300
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "topsecret" not in page and "abc123" not in page and "/services/" not in page
    assert "hooks.example.com" in page and "data.example.com" in page
    assert 'value="09:30"' in page
    # Blank URL keeps the saved value; blank numbers clear; clear box removes.
    client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"source_url_clear": "on", "freshness_time": ""},
    )
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_url"] is None and settings["webhook_url"] == secret
    assert (
        settings["freshness_time"] is None and settings["row_count_change_pct"] is None
    )


@pytest.mark.parametrize(
    "data",
    [
        {"source_url": "http://data.example.com/x.csv"},
        {"webhook_url": "https://internal.example.com/hook"},
        {"webhook_url": "https://u:p@hooks.example.com/"},
        {"freshness_time": "25:00"},
        {"freshness_utc_offset_minutes": "900"},
        {"row_count_change_pct": "-1"},
        {"row_count_change_pct": "nan"},
    ],
)
def test_settings_validation(client, db, public_dns, data):
    dataset_id = make_dataset(db)
    resp = client.post(f"/datasets/{dataset_id}/recurring-settings", data=data)
    assert resp.status_code == 400 and b'role="alert"' in resp.data
    assert store.get_dataset_settings(db, dataset_id)["source_url"] is None


def test_settings_owner_only(app, client, db):
    dataset_id = make_dataset(db)
    other = login(app.test_client(), "intruder")
    assert (
        other.post(f"/datasets/{dataset_id}/recurring-settings", data={}).status_code
        == 404
    )
    assert other.post(f"/datasets/{dataset_id}/fetch-now").status_code == 404


def test_fetch_now_success_and_failure(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://data.example.com/secret-path.csv"}
    )
    monkeypatch.setattr(netguard, "fetch_https_file", lambda url, **kw: (CLEAN.encode(), "text/csv"))
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert resp.status_code == 302
    run = store.get_run(db, int(resp.headers["Location"].rsplit("/", 1)[1]))
    assert run["source"] == "url" and run["filename"] == monitor.URL_FILENAME

    def boom(url, **kw):
        raise netguard.NetGuardError("Source returned HTTP 500.")

    monkeypatch.setattr(netguard, "fetch_https_file", boom)
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    page = resp.get_data(as_text=True)
    assert resp.status_code == 400 and "Fetch failed: Source returned HTTP 500." in page
    assert "secret-path" not in page


# --- Scheduler URL source ---


def test_scheduler_fetches_url_source(db, client, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_schedule(db, dataset_id, 60, True)
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://d.example.com/x.csv"}
    )
    monkeypatch.setattr(netguard, "fetch_https_file", lambda url, **kw: (CLEAN.encode(), "text/csv"))
    far = "2999-01-01T00:00:00+00:00"
    made = monitor.run_due_checks(db, now=far)
    assert len(made) == 1
    assert store.get_run(db, made[0]["run_id"])["source"] == "url"


def test_scheduler_fetch_failure_makes_no_run_and_advances(
    db, client, monkeypatch, caplog
):
    dataset_id = make_dataset(db)
    store.upsert_schedule(db, dataset_id, 60, True)
    store.set_last_csv(db, dataset_id, CLEAN, "old.csv")
    store.upsert_dataset_settings(
        db, dataset_id, {"source_url": "https://d.example.com/tok3n.csv"}
    )

    def boom(url, **kw):
        raise netguard.NetGuardError("Could not resolve the host name.")

    monkeypatch.setattr(netguard, "fetch_https_file", boom)
    far = "2999-01-01T00:00:00+00:00"
    assert monitor.run_due_checks(db, now=far) == []
    assert store.list_runs(db, dataset_id) == []
    assert store.get_schedule(db, dataset_id)["next_run_at"] > far
    assert "NetGuardError" in caplog.text and "tok3n" not in caplog.text


# --- Freshness ---


def freshness_setup(db, created_at="2026-01-01T00:00:00+00:00"):
    dataset_id = make_dataset(db)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE datasets SET created_at = ? WHERE id = ?", (created_at, dataset_id)
        )
    store.upsert_dataset_settings(
        db,
        dataset_id,
        {"freshness_time": "09:00", "freshness_utc_offset_minutes": -300},
    )
    return dataset_id


def add_run(db, dataset_id, source, created_at, rows=2):
    result = {
        "score": 100.0,
        "total_rows": rows,
        "checks_run": 1,
        "column_stats": {},
        "summary": {"errors": 0, "warnings": 0},
        "violations": [],
    }
    run_id = store.save_run(db, dataset_id, "f.csv", result, source=source)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE runs SET created_at = ? WHERE id = ?", (created_at, run_id)
        )
    return run_id


# 09:00 at UTC-05:00 on 2026-06-10 is 14:00 UTC.
BEFORE = datetime.datetime(2026, 6, 10, 13, 59, tzinfo=UTC)
AFTER = datetime.datetime(2026, 6, 10, 14, 1, tzinfo=UTC)


def test_freshness_before_deadline_no_alert(db, client):
    freshness_setup(db)
    assert monitor.evaluate_freshness(db, now=BEFORE) == []


def test_freshness_missed_alerts_once_per_day(db, client):
    dataset_id = freshness_setup(db)
    created = monitor.evaluate_freshness(db, now=AFTER)
    assert len(created) == 1 and created[0]["rule"] == "freshness_missed"
    assert created[0]["run_id"] is None
    assert "09:00 UTC-05:00 on 2026-06-10" in created[0]["message"]
    assert monitor.evaluate_freshness(db, now=AFTER + datetime.timedelta(hours=1)) == []
    alerts = store.list_alerts(db, run_owner(db))
    assert [a["dataset_id"] for a in alerts] == [dataset_id]
    nextday = monitor.evaluate_freshness(db, now=AFTER + datetime.timedelta(days=1))
    assert len(nextday) == 1


@pytest.mark.parametrize("source", ["manual", "api", "url"])
@pytest.mark.parametrize("arrived", ["13:55:00", "14:00:00"])
def test_freshness_delivery_satisfies(db, client, source, arrived):
    dataset_id = freshness_setup(db)
    add_run(db, dataset_id, source, f"2026-06-10T{arrived}+00:00")
    assert monitor.evaluate_freshness(db, now=AFTER) == []


def test_freshness_scheduled_empty_previous_deadline_and_late_runs_do_not_satisfy(db, client):
    dataset_id = freshness_setup(db)
    add_run(db, dataset_id, "scheduled", "2026-06-10T13:59:30+00:00")
    add_run(db, dataset_id, "api", "2026-06-10T13:59:31+00:00", rows=0)
    add_run(db, dataset_id, "manual", "2026-06-09T14:00:00+00:00")
    add_run(db, dataset_id, "url", "2026-06-10T14:01:00+00:00")
    assert len(monitor.evaluate_freshness(db, now=AFTER)) == 1


def test_freshness_dataset_created_after_deadline(db, client):
    freshness_setup(db, created_at="2026-06-10T14:00:30+00:00")
    assert monitor.evaluate_freshness(db, now=AFTER) == []


def test_freshness_positive_offset_uses_local_date(db, client):
    dataset_id = make_dataset(db)
    with store._connect(db) as conn:
        conn.execute("UPDATE datasets SET created_at = '2026-01-01T00:00:00+00:00'")
    store.upsert_dataset_settings(
        db, dataset_id, {"freshness_time": "06:00", "freshness_utc_offset_minutes": 600}
    )
    # 2026-06-10 21:00 UTC is 07:00 on 2026-06-11 at UTC+10:00.
    created = monitor.evaluate_freshness(
        db, now=datetime.datetime(2026, 6, 10, 21, 0, tzinfo=UTC)
    )
    assert "on 2026-06-11" in created[0]["message"]


# --- Row count change ---


def test_row_count_change_alerts(db, client):
    dataset_id = make_dataset(db)
    dataset = store.get_dataset(db, dataset_id)
    store.upsert_dataset_settings(db, dataset_id, {"row_count_change_pct": 50})
    ten = "order_id,amount\n" + "".join(f"{i},1\n" for i in range(10))
    fourteen = "order_id,amount\n" + "".join(f"{i},1\n" for i in range(14))
    four = "order_id,amount\n" + "".join(f"{i},1\n" for i in range(4))
    monitor.execute_run(db, dataset, ten, "a.csv")
    monitor.execute_run(db, dataset, fourteen, "b.csv")  # +40%: under limit
    assert store.list_alerts(db, run_owner(db)) == []
    monitor.execute_run(db, dataset, four, "c.csv")  # -71.4%
    alerts = store.list_alerts(db, run_owner(db))
    assert len(alerts) == 1 and alerts[0]["rule"] == "row_count_change"
    assert "from 14 to 4" in alerts[0]["message"] and "-71.4%" in alerts[0]["message"]


def test_row_count_from_zero_alerts(db, client):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(db, dataset_id, {"row_count_change_pct": 1000})
    add_run(db, dataset_id, "manual", "2026-06-10T00:00:00+00:00", rows=0)
    monitor.execute_run(db, store.get_dataset(db, dataset_id), CLEAN, "a.csv")
    alerts = store.list_alerts(db, run_owner(db))
    assert alerts[0]["message"].startswith("Row count changed from 0 to 2")


# --- Webhooks ---


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(url, payload, timeout=5, **kwargs):
        sent.append((url, payload, timeout))
        return fake_post.status

    fake_post.status = 200
    monkeypatch.setattr(netguard, "post_https_json", fake_post)
    return sent, fake_post


def test_webhook_payload_for_new_alert(db, client, posts):
    sent, _ = posts
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, 99.0, None)
    store.upsert_dataset_settings(
        db, dataset_id, {"webhook_url": "https://hooks.example.com/x"}
    )
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), DIRTY, "d.csv"
    )
    assert len(sent) == 1
    url, payload, timeout = sent[0]
    assert url == "https://hooks.example.com/x" and 0 < timeout <= 5
    assert payload["text"].startswith("DataWatch alert for orders:")
    assert payload["event"] == "alert.created"
    assert payload["dataset"] == {"id": dataset_id, "name": "orders"}
    assert payload["alert"]["rule"] == "score_below" and payload["alert"]["id"]
    assert payload["run"] == {
        "id": run_id,
        "score": payload["run"]["score"],
        "errors": 2,
        "total_rows": 4,
        "report_path": f"/runs/{run_id}",
    }
    assert payload["created_at"]


def test_webhook_retries_once_and_never_breaks_the_run(
    db, client, posts, caplog, monkeypatch
):
    sent, fake = posts
    fake.status = 500
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    store.upsert_dataset_settings(
        db, dataset_id, {"webhook_url": "https://hooks.example.com/s3cret"}
    )
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), DIRTY, "d.csv"
    )
    assert run_id and len(sent) == 2
    assert "status=500" in caplog.text and "s3cret" not in caplog.text

    def raising(url, payload, timeout=5, **kwargs):
        raise netguard.NetGuardError("refused")

    monkeypatch.setattr(netguard, "post_https_json", raising)
    run_id2, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), DIRTY, "d.csv"
    )
    assert run_id2 > run_id and "NetGuardError" in caplog.text


def test_webhook_threaded_by_default(db, client, posts, monkeypatch):
    sent, _ = posts
    monkeypatch.delenv("DATAWATCH_WEBHOOK_SYNC")
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id, {"webhook_url": "https://hooks.example.com/x"}
    )
    monitor.dispatch_webhook(
        db, {"id": dataset_id, "name": "orders"}, {"id": 1, "rule": "r", "message": "m"}
    )
    monitor._webhook_queue.join()
    assert len(sent) == 1 and sent[0][1]["run"] is None


def test_freshness_alert_dispatches_webhook_only_when_new(db, client, posts):
    sent, _ = posts
    dataset_id = freshness_setup(db)
    store.upsert_dataset_settings(
        db,
        dataset_id,
        {
            "freshness_time": "09:00",
            "freshness_utc_offset_minutes": -300,
            "webhook_url": "https://hooks.example.com/x",
        },
    )
    monitor.evaluate_freshness(db, now=AFTER)
    monitor.evaluate_freshness(db, now=AFTER)
    assert len(sent) == 1 and sent[0][1]["alert"]["rule"] == "freshness_missed"


def test_no_webhook_without_url(db, client, posts):
    sent, _ = posts
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, 99.0, None)
    monitor.execute_run(db, store.get_dataset(db, dataset_id), DIRTY, "d.csv")
    assert sent == []


# --- Share links ---


def share(client, run_id, days="7"):
    resp = client.post(f"/runs/{run_id}/share", data={"expires_days": days})
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    page = resp.get_data(as_text=True)
    url = re.search(r'value="(http[^"]+/share/[^"]+)"', page).group(1)
    return url.split("localhost", 1)[1], page


@pytest.fixture
def shared(app, client, db):
    dataset_id = make_dataset(db)
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), DIRTY, "dirty.csv"
    )
    path, page = share(client, run_id)
    return run_id, path, page


def test_share_link_shown_once_and_listed(client, db, shared):
    run_id, path, page = shared
    token = path.rsplit("/", 1)[1]
    assert len(token) >= 43 and "Active" in page
    later = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert token not in later and "Active" in later
    with store._connect(db) as conn:
        stored = conn.execute("SELECT token_hash FROM share_links").fetchone()[0]
    assert stored == store._token_key(token)


def test_share_bad_expiry_and_owner_only(app, client, db, shared):
    run_id, _, _ = shared
    assert (
        client.post(f"/runs/{run_id}/share", data={"expires_days": "3"}).status_code
        == 400
    )
    other = login(app.test_client(), "intruder")
    assert (
        other.post(f"/runs/{run_id}/share", data={"expires_days": "7"}).status_code
        == 404
    )
    link_id = store.list_share_links(db, run_id)[0]["id"]
    assert other.post(f"/runs/{run_id}/share/{link_id}/revoke").status_code == 404


def test_public_share_page(app, db, shared):
    run_id, path, _ = shared
    anon = app.test_client()
    resp = anon.get(path)
    page = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "noindex" in resp.headers["X-Robots-Tag"] and 'name="robots"' in page
    assert "owner" not in page and "orders" in page and "dirty.csv" in page
    assert (
        "Failed" in page
        and "<td>amount</td><td>range</td><td>1</td>" in page.replace("\n", "")
    )
    anon.get(path)
    link = store.list_share_links(db, run_id)[0]
    assert link["open_count"] == 2 and link["last_opened_at"]


def test_share_downloads(app, db, shared):
    _, path, _ = shared
    anon = app.test_client()
    bad = anon.get(path + "/bad.csv")
    assert bad.headers["Cache-Control"] == "no-store"
    bad_rows = list(csv.reader(io.StringIO(bad.get_data(as_text=True))))
    clean_rows = list(
        csv.reader(io.StringIO(anon.get(path + "/clean.csv").get_data(as_text=True)))
    )
    assert bad_rows == [
        ["order_id", "amount"],
        ["2", "'-5"],
        ["3", '\'=HYPERLINK("x")'],
    ]
    assert clean_rows == [["order_id", "amount"], ["1", "10"], ["4", "7"]]
    vio = list(
        csv.reader(
            io.StringIO(anon.get(path + "/violations.csv").get_data(as_text=True))
        )
    )
    assert vio[0] == [
        "row", "column", "rule", "severity", "value", "acknowledged",
    ]
    assert ["2", "amount", "range", "error", "'-5", ""] in vio
    assert anon.get(path + "/other.csv").status_code == 404


def test_share_old_run_without_source(app, db, shared):
    run_id, path, _ = shared
    with store._connect(db) as conn:
        conn.execute("UPDATE runs SET source_csv_text = NULL")
    anon = app.test_client()
    page = anon.get(path).get_data(as_text=True)
    assert "bad.csv" not in page and "not available for this run" in page
    assert anon.get(path + "/clean.csv").status_code == 410
    assert anon.get(path + "/violations.csv").status_code == 200


def test_share_revoked_expired_unknown_look_the_same(app, client, db, shared):
    run_id, path, _ = shared
    anon = app.test_client()
    unknown = anon.get("/share/" + "x" * 43)
    link_id = store.list_share_links(db, run_id)[0]["id"]
    assert client.post(f"/runs/{run_id}/share/{link_id}/revoke").status_code == 302
    revoked = anon.get(path)
    path2, _ = share(client, run_id)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE share_links SET expires_at = '2000-01-01T00:00:00+00:00'"
            " WHERE revoked_at IS NULL"
        )
    expired = anon.get(path2)
    assert unknown.status_code == revoked.status_code == expired.status_code == 404
    assert unknown.data == revoked.data == expired.data
    assert anon.get(path2 + "/violations.csv").status_code == 404
    page = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert "Revoked" in page and "Expired" in page


# --- Usage ---


def test_usage_counts(app, client, db, shared):
    dataset_id = make_dataset(db)
    store.upsert_schedule(db, dataset_id, 60, True)
    make_key(client)
    usage = store.usage_counts(db, run_owner(db))
    assert usage["datasets"] == 2
    assert usage["recurring_contracts"] == 1
    assert usage["runs_this_month"] == 1
    assert usage["active_api_keys"] == 1
    assert usage["active_share_links"] == 1
    assert usage["runs_total"] == 1
    assert usage["source_bytes"] > 0
    assert usage["quota_datasets"] == store.MAX_DATASETS_PER_ACCOUNT
    assert usage["quota_runs"] == store.MAX_RUNS_PER_ACCOUNT
    assert usage["quota_source_bytes"] == store.MAX_SOURCE_BYTES_PER_ACCOUNT
    assert (
        store.usage_counts(
            db, run_owner(db), now=datetime.datetime(2999, 1, 1, tzinfo=UTC)
        )["runs_this_month"]
        == 0
    )
    page = client.get("/account").get_data(as_text=True)
    assert "Runs this month" in page and 'href="/account"' in page


def test_create_alert_dedupe(db, client):
    dataset_id = make_dataset(db)
    assert store.create_alert(db, dataset_id, None, "r", "m", dedupe_key="k")
    assert store.create_alert(db, dataset_id, None, "r", "m", dedupe_key="k") is None
    assert store.create_alert(db, dataset_id, None, "r", "m") != store.create_alert(
        db, dataset_id, None, "r", "m"
    )


def test_get_run_does_not_load_source_text(db, client):
    dataset_id = make_dataset(db)
    run_id, _ = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), CLEAN, "a.csv"
    )
    assert "source_csv_text" not in store.get_run(db, run_id)
    assert store.get_run_source_text(db, run_id) == CLEAN


def test_api_key_cap_is_atomic(db, client):
    from secrets import token_urlsafe

    owner = run_owner(db)
    gate = threading.Barrier(8)

    def create(_):
        gate.wait(timeout=5)
        return store.create_api_key(db, owner, "parallel", token_urlsafe(32), max_active=2)

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(create, range(8)))
    assert sum(key_id is not None for key_id in ids) == 2
    assert len(store.list_api_keys(db, owner)) == 2


def test_account_rate_limit_survives_key_rotation(db, client, monkeypatch):
    monkeypatch.setattr(ingest_account, "ingest_limiter", recurring.KeyRateLimiter(limit=1))
    monkeypatch.setattr(ingest_account, "account_ingest_limiter", recurring.KeyRateLimiter(limit=2))
    url = f"/api/datasets/{make_dataset(db)}/ingest"
    for _ in range(2):
        key = make_key(client)
        assert client.post(url, data=CLEAN, headers={"X-API-Key": key}).status_code == 201
        key_id = store.authenticate_api_key(db, key)["id"]
        assert client.post(f"/account/api-keys/{key_id}/revoke").status_code == 302
    resp = client.post(url, data=CLEAN, headers={"X-API-Key": make_key(client)})
    assert resp.status_code == 429 and int(resp.headers["Retry-After"]) > 0
    assert "per account" in resp.json["error"]


def test_ingest_replays_across_keys_and_failure_does_not_burn_key(db, client, posts):
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": "https://hooks.example.com/x"})
    url = f"/api/datasets/{dataset_id}/ingest"
    headers = {"X-API-Key": make_key(client), "Idempotency-Key": "delivery-1"}
    assert client.post(url, data=CLEAN, headers={"Idempotency-Key": "delivery-1"}).status_code == 401
    assert client.post(url, data=DIRTY, headers={**headers, "Idempotency-Key": "x" * 201}).status_code == 400
    assert client.post(url, data=b"\xff", headers=headers).status_code == 400
    assert store.list_api_keys(db, run_owner(db))[0]["last_used_at"] is None
    first = client.post(url, data=DIRTY, headers=headers)
    assert first.status_code == 201
    headers["X-API-Key"] = make_key(client)
    conflict = client.post(url, data=CLEAN, headers=headers)
    assert conflict.status_code == 409 and "different payload" in conflict.json["error"]
    replay = client.post(url, data=DIRTY, headers=headers)
    assert replay.status_code == 201 and replay.json == first.json
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert len(store.list_runs(db, dataset_id)) == 1
    assert len(store.list_alerts(db, run_owner(db))) == len(posts[0]) == 1

    with store._connect(db) as conn:
        row = conn.execute("SELECT run_id FROM ingest_idempotency").fetchone()
        assert row["run_id"] == first.json["run_id"]
        conn.execute("UPDATE ingest_idempotency SET expires_at = '2000-01-01'")
    again = client.post(url, data=DIRTY, headers=headers)
    assert again.status_code == 201 and "Idempotency-Replayed" not in again.headers
    assert again.json["run_id"] != first.json["run_id"]
    with store._connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ingest_idempotency").fetchone()[0] == 1


def test_ingest_in_flight_conflict_and_validation_cap(app, db, client, monkeypatch):
    dataset_id = make_dataset(db)
    url = f"/api/datasets/{dataset_id}/ingest"
    api_key = make_key(client)
    gate = threading.Barrier(3)
    release = threading.Event()
    execute_run = monitor.execute_run

    def slow(*args, **kwargs):
        gate.wait(timeout=5)
        assert release.wait(5)
        return execute_run(*args, **kwargs)

    monkeypatch.setattr(monitor, "execute_run", slow)

    def ingest(idempotency_key, data=CLEAN):
        return app.test_client().post(
            url, data=data,
            headers={"X-API-Key": api_key, "Idempotency-Key": idempotency_key},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ingest, "first")
        second = pool.submit(ingest, "second")
        try:
            gate.wait(timeout=5)
            duplicate = ingest("first")
            assert duplicate.status_code == 409 and "in progress" in duplicate.json["error"]
            conflict = ingest("first", DIRTY)
            assert conflict.status_code == 409 and "different payload" in conflict.json["error"]
            excess = ingest("third")
            assert excess.status_code == 429 and excess.is_json and excess.headers["Retry-After"]
        finally:
            release.set()
        assert first.result().status_code == second.result().status_code == 201
    monkeypatch.setattr(monitor, "execute_run", execute_run)
    assert ingest("third").status_code == 201


def test_share_https_from_backend_http_and_no_cookie_secret(db, client):
    run_id, _ = monitor.execute_run(db, store.get_dataset(db, make_dataset(db)), DIRTY, "d.csv")
    client.set_cookie("session", client.get_cookie("session").value, domain="public.example")
    resp = client.post(
        f"/runs/{run_id}/share", base_url="http://public.example",
        data={"expires_days": "7"},
    )
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    url = re.search(r'value="(https://[^"/]+/share/[^"]+)"', resp.text).group(1)
    assert "public.example" not in url  # untrusted Host never reflected
    token = urlsplit(url).path.rsplit("/", 1)[1]
    with client.session_transaction(base_url="http://public.example") as session:
        assert token not in repr(dict(session))
        assert "new_share_url" not in session
    assert token not in client.get(f"/runs/{run_id}").text
    assert "violation values" in resp.text and "only with intended recipients" in resp.text


def test_configured_origin_applies_to_share_ingest_and_webhook(db, client, monkeypatch, posts):
    origin = "https://reports.example"
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", origin)
    dataset_id = make_dataset(db)
    store.set_alert_rules(db, dataset_id, None, 0)
    store.upsert_dataset_settings(db, dataset_id, {"webhook_url": "https://hooks.example.com/x"})
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest", data=DIRTY,
        headers={"X-API-Key": make_key(client)},
    )
    assert resp.status_code == 201
    run_id = resp.json["run_id"]
    path = f"/runs/{run_id}"
    payload_run = posts[0][0][1]["run"]
    assert payload_run["report_path"] == path
    assert resp.json["report_url"] == payload_run["report_url"] == origin + path
    share_resp = client.post(path + "/share", data={"expires_days": "7"})
    assert f'value="{origin}/share/' in share_resp.text


@pytest.mark.parametrize("origin", [
    "http://reports.example", "https://reports.example/", "https://reports.example?",
    "https://reports.example#foo", "https://user@reports.example", "https://[::1]extra",
    "https://reports.example:bad",
])
def test_invalid_public_origin_rejected(monkeypatch, origin):
    monkeypatch.setenv("DATAWATCH_PUBLIC_ORIGIN", origin)
    with pytest.raises(ValueError, match="DATAWATCH_PUBLIC_ORIGIN"):
        create_app()


def test_manual_fetch_account_and_global_cap_shared_with_scheduler(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(db, dataset_id, {"source_url": "https://data.example.com/x"})
    store.upsert_schedule(db, dataset_id, 60, True)
    monkeypatch.setattr(netguard, "fetch_https_file", lambda url, **kw: pytest.fail("unexpected fetch"))
    route = f"/datasets/{dataset_id}/fetch-now"
    with monitor.fetch_slot(run_owner(db)) as admitted:
        assert admitted
        resp = client.post(route)
        assert resp.status_code == 429 and "Too many fetches" in resp.text
    with monitor.fetch_slot(200) as first, monitor.fetch_slot(201) as second:
        assert first and second
        assert client.post(route).status_code == 429
        assert monitor.run_due_checks(db, now="2999-01-01T00:00:00+00:00") == []
    monkeypatch.setattr(netguard, "fetch_https_file", lambda url, **kw: (CLEAN.encode(), "text/csv"))
    assert client.post(route).status_code == 302


def test_malformed_urls_return_safe_errors(client, db):
    dataset_id = make_dataset(db)
    bad = "https://[::1/private-secret"
    resp = client.post(f"/datasets/{dataset_id}/recurring-settings", data={"source_url": bad})
    assert resp.status_code == 400 and "private-secret" not in resp.text
    store.upsert_dataset_settings(db, dataset_id, {"source_url": bad})
    resp = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert resp.status_code == 400 and "private-secret" not in resp.text


def test_webhook_queue_drops_excess_with_two_workers(db, client, monkeypatch, caplog):
    monkeypatch.delenv("DATAWATCH_WEBHOOK_SYNC")
    dataset_id = make_dataset(db)
    other_id = make_dataset(db)
    for ds_id in (dataset_id, other_id):
        store.upsert_dataset_settings(
            db, ds_id,
            {"webhook_url": "https://hooks.example.com/private"})
    release = threading.Event()
    both_running = threading.Event()
    workers = set()

    def deliver(url, payload, **kwargs):
        workers.add(threading.get_ident())
        if len(workers) == 2:
            both_running.set()
        release.wait(5)
        return {"ok": True, "http_status": 200,
                "error_type": None, "attempts": 1}

    monkeypatch.setattr(monitor, "_deliver_webhook", deliver)
    dataset = store.get_dataset(db, dataset_id)
    other = store.get_dataset(db, other_id)
    alert = {"id": 1, "rule": "r", "message": "m"}
    try:
        # One in flight per dataset: both workers run only
        # because two datasets have work.
        monitor.dispatch_webhook(db, dataset, alert)
        monitor.dispatch_webhook(db, other, alert)
        assert both_running.wait(5)
        # One noisy dataset queues at most half the queue.
        for _ in range(101):
            monitor.dispatch_webhook(db, dataset, alert)
        assert len(workers) == 2
        assert monitor._webhook_queue.qsize() == \
            monitor.WEBHOOK_DATASET_QUEUE_CAP
        assert caplog.text.count("event=webhook_queue_full") >= 1
        assert "private" not in caplog.text
    finally:
        release.set()
        monitor._webhook_queue.join()


def test_webhook_retry_shares_delivery_deadline(monkeypatch):
    now = 10
    timeouts = []

    def post(url, payload, timeout, **kwargs):
        nonlocal now
        timeouts.append(timeout)
        now += 4
        return 503

    monkeypatch.setattr(monitor.time, "monotonic", lambda: now)
    monkeypatch.setattr(netguard, "post_https_json", post)
    result = monitor._deliver_webhook("https://hooks.example.com/x", {})
    assert result["ok"] is False and result["http_status"] == 503
    assert result["attempts"] == 2
    assert timeouts == [5, 1]


def test_share_exports_quote_and_neutralize_headers_and_cells():
    from flask import Flask

    values = ["=a", "+a", "-a", "@a", "\ta", "\ra", "\na", "  =a", "  \ta",
              "＝a", " ＋a", "－a", "＠a", "\u3000＝a", "ordinary"]
    sanitized = ["'" + v for v in values[:-1]] + [values[-1]]
    with Flask(__name__).app_context():
        resp = recurring._csv_download([values, values], "test.csv")
    text = resp.get_data(as_text=True)
    assert list(csv.reader(io.StringIO(text))) == [sanitized, sanitized]
    assert text.endswith(',"ordinary"\r\n')


def test_run_source_ttl_and_byte_quota_keep_metadata(db, client, app):
    owner_dataset = store.get_dataset(db, make_dataset(db))
    login(app.test_client(), "other")
    other_dataset = store.get_dataset(db, make_dataset(db, "other"))
    old, _ = monitor.execute_run(db, owner_dataset, DIRTY, "old.csv")
    oldest, _ = monitor.execute_run(db, owner_dataset, CLEAN, "first.csv")
    newest, _ = monitor.execute_run(db, owner_dataset, CLEAN, "second.csv")
    other, _ = monitor.execute_run(db, other_dataset, CLEAN, "other.csv")
    with store._connect(db) as conn:
        conn.execute("UPDATE runs SET created_at = '2000-01-01' WHERE id = ?", (old,))
        conn.execute("UPDATE runs SET source_csv_text = 'é' WHERE id IN (?, ?)", (oldest, newest))
    store.purge_run_sources(db, owner_dataset["user_id"], max_bytes=3)
    assert store.get_run_source_text(db, old) is None
    assert store.get_run_source_text(db, oldest) is None
    assert store.get_run_source_text(db, newest) == "é"
    assert store.get_run_source_text(db, other) == CLEAN
    assert store.get_run(db, old)["violations"]
    assert store.get_run(db, oldest)["total_rows"] == 2


def test_scheduler_checks_freshness_before_due_fetches(monkeypatch):
    calls = []

    class OneTick:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            with pytest.raises(StopIteration):
                self.target()

    def stop(_seconds):
        raise StopIteration

    monkeypatch.setattr(monitor.threading, "Thread", OneTick)
    monkeypatch.setattr(monitor.time, "sleep", stop)
    monkeypatch.setattr(monitor, "evaluate_freshness", lambda _: calls.append("freshness"))
    monkeypatch.setattr(monitor, "run_due_checks", lambda _: calls.append("fetch"))
    monitor.start_scheduler("unused")
    assert calls == ["freshness", "fetch"]
