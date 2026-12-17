"""Track CF: hidden-cost safety audit fixes.

Hard caps that stop outbound work (mail, webhook, fetch, edge),
circuit breakers on provider failure, cross-user object routes, and
the chart data-table alternative. The audit itself lives in
docs/hidden-cost-audit.md.
"""

import datetime
import os

import pytest

import mailer
import monitor
import webhook_hourly
import netguard
import recurring
import recurring_settings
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


def login(client, username="owner"):
    client.post("/register",
                data={"username": username, "password": "password123"})
    return client


@pytest.fixture
def client(app):
    return login(app.test_client())


def make_dataset(db, username="owner"):
    user = store.get_user(db, username)
    return store.create_dataset(db, user["id"], "orders", CONTRACT)


def _mail_env(monkeypatch, cap=None):
    monkeypatch.setenv("DATAWATCH_MAIL_TRANSPORT", "resend")
    monkeypatch.setenv("DATAWATCH_RESEND_API_KEY", "test-key")
    monkeypatch.setenv("DATAWATCH_MAIL_FROM", "DataWatch <a@b.example>")
    monkeypatch.setenv("DATAWATCH_MAIL_SYNC", "1")
    if cap is not None:
        monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", str(cap))


def test_mail_daily_cap_stops_sending(monkeypatch):
    _mail_env(monkeypatch, cap=2)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 200)
    assert mailer.send_now("x@y.example", "s", "t") is True
    assert mailer.send_now("x@y.example", "s", "t") is True
    # The cap stops the third send before any network call.
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert mailer.dispatch("x@y.example", "s", "t") is False
    assert len(calls) == 2
    assert mailer.counters()["capped"] >= 2


def test_mail_daily_cap_zero_and_invalid(monkeypatch):
    _mail_env(monkeypatch, cap=0)
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 200)
    assert mailer.send_now("x@y.example", "s", "t") is False
    monkeypatch.setenv("DATAWATCH_MAIL_DAILY_CAP", "banana")
    assert mailer.daily_cap() == mailer.DEFAULT_DAILY_CAP


def test_mail_circuit_breaker_opens_and_stops(monkeypatch):
    _mail_env(monkeypatch, cap=100)
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 500)
    for _ in range(mailer.CIRCUIT_FAILURES):
        assert mailer.send_now("x@y.example", "s", "t") is False
    # Circuit open: no further network calls until it closes.
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == mailer.CIRCUIT_FAILURES
    assert mailer.counters()["circuit_open"] >= 1


def _webhook_dataset(db):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    return store.get_dataset(db, dataset_id)


def test_webhook_dataset_hourly_cap_stops_dispatch(
        client, db, monkeypatch):
    dataset = _webhook_dataset(db)
    monkeypatch.setattr(webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 2)
    posts = []
    monkeypatch.setattr(
        netguard, "post_https_json",
        lambda *a, **k: posts.append(1) or 200)
    alert = {"id": 1, "rule": "r", "message": "m"}
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]
    blocked = monitor.dispatch_webhook(db, dataset, alert)
    assert blocked["ok"] is False
    assert blocked["error_type"] == "dataset_capped"
    assert blocked["attempts"] == 0
    assert len(posts) == 2


def test_webhook_circuit_breaker_and_test_bypass(
        client, db, monkeypatch):
    dataset = _webhook_dataset(db)
    status = {"code": 500}
    posts = []

    def post(url, payload, timeout=5, **kwargs):
        posts.append(1)
        return status["code"]

    monkeypatch.setattr(netguard, "post_https_json", post)
    alert = {"id": 1, "rule": "r", "message": "m"}
    for _ in range(monitor.WEBHOOK_CIRCUIT_FAILURES):
        assert not monitor.dispatch_webhook(db, dataset, alert)["ok"]
    sent_before = len(posts)
    blocked = monitor.dispatch_webhook(db, dataset, alert)
    assert blocked["error_type"] == "circuit_open"
    assert blocked["attempts"] == 0
    assert len(posts) == sent_before
    # The owner test send still goes out, proves the fix, and a
    # success closes the breaker for real alerts again.
    status["code"] = 200
    assert monitor.send_test_webhook(db, dataset)["ok"]
    assert monitor.dispatch_webhook(db, dataset, alert)["ok"]


def test_edge_rate_limit_stops_flood(app):
    app.config["EDGE_RATE_LIMIT_PER_MINUTE"] = 3
    client = app.test_client()
    for _ in range(3):
        assert client.get("/check").status_code == 200
    resp = client.get("/check")
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) >= 1
    # Health checks are exempt so monitoring never trips the cap.
    assert client.get("/healthz").status_code == 200


def test_fetch_now_hourly_cap(client, db, monkeypatch):
    dataset_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"source_url": "https://example.com/orders.csv"})
    monkeypatch.setattr(
        recurring_settings, "fetch_now_limiter",
        recurring.KeyRateLimiter(limit=1, window=3600))
    monkeypatch.setattr(
        netguard, "fetch_https_file",
        lambda *a, **k: (CLEAN.encode(), "text/csv"))
    first = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert first.status_code == 302
    second = client.post(f"/datasets/{dataset_id}/fetch-now")
    assert second.status_code == 429
    assert b"Too many manual fetches" in second.data


def test_cross_user_object_routes_all_404(app, client, db):
    dataset_id = make_dataset(db)
    dataset = store.get_dataset(db, dataset_id)
    run_id, _ = monitor.execute_run(db, dataset, CLEAN, "orders.csv")
    expires = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(days=7)).isoformat()
    link_id = store.create_share_link(
        db, run_id, "cf-share-token", expires)
    other = login(app.test_client(), "intruder")
    gets = [
        f"/datasets/{dataset_id}",
        f"/datasets/{dataset_id}/contract.json",
        f"/datasets/{dataset_id}/edit",
        f"/datasets/{dataset_id}/versions/1",
        f"/datasets/{dataset_id}/delete",
        f"/runs/{run_id}",
        f"/runs/{run_id}/export",
        f"/api/datasets/{dataset_id}/runs",
    ]
    posts = [
        f"/datasets/{dataset_id}/run",
        f"/datasets/{dataset_id}/run-now",
        f"/datasets/{dataset_id}/schedule",
        f"/datasets/{dataset_id}/alert-rules",
        f"/datasets/{dataset_id}/allowed-values",
        f"/datasets/{dataset_id}/archive",
        f"/datasets/{dataset_id}/clone",
        f"/datasets/{dataset_id}/retention",
        f"/datasets/{dataset_id}/recurring-settings",
        f"/datasets/{dataset_id}/fetch-now",
        f"/datasets/{dataset_id}/webhook-test",
        f"/runs/{run_id}/share",
        f"/runs/{run_id}/share/{link_id}/revoke",
    ]
    for path in gets:
        assert other.get(path).status_code == 404, path
    for path in posts:
        assert other.post(path, data={}).status_code == 404, path
    # Nothing changed behind the 404s.
    assert store.get_dataset(db, dataset_id) is not None
    assert len(store.list_runs(db, dataset_id)) == 1
    assert store.get_active_share_link(db, "cf-share-token") is not None


def test_chart_has_linked_data_table(client, db):
    dataset_id = make_dataset(db)
    dataset = store.get_dataset(db, dataset_id)
    monitor.execute_run(db, dataset, CLEAN, "orders.csv")
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert 'href="#run-history"' in page
    assert 'id="run-history"' in page
    assert "run behind the score trend chart" in page
    statement = client.get("/accessibility").get_data(as_text=True)
    assert "run history table right below it" in statement
    assert "no\n  data-table alternative" not in statement


def test_no_marketing_send_path():
    # TCPA guard: the only outbound message kinds are transactional
    # (verify, reset, alert). No SMS, call, or marketing sender
    # exists in the send paths.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("mailer.py", "monitor.py", "trust.py"):
        source = open(os.path.join(root, name)).read().lower()
        for banned in ("twilio", "send_sms", "marketing",
                       "newsletter", "promotional"):
            assert banned not in source, (name, banned)


def test_mail_cap_persists_across_restart(monkeypatch, tmp_path):
    _mail_env(monkeypatch, cap=1)
    monkeypatch.setenv(
        "DATAWATCH_DB", str(tmp_path / "guard.db"))
    calls = []
    monkeypatch.setattr(
        mailer, "_post_json",
        lambda *a, **k: calls.append(1) or 200)
    assert mailer.send_now("x@y.example", "s", "t") is True
    # A restart clears in-process state only; the persisted count
    # must still stop the next send.
    with mailer._guard_lock:
        mailer._guard.update(
            day=None, pools={}, recipients={},
            consecutive_failures=0, open_until=0.0)
    assert mailer.send_now("x@y.example", "s", "t") is False
    assert len(calls) == 1


def test_mail_alert_subpool_protects_auth_mail(monkeypatch):
    _mail_env(monkeypatch, cap=4)
    monkeypatch.setattr(mailer, "_post_json", lambda *a, **k: 200)
    assert mailer.send_now(
        "a@y.example", "s", "t", kind="alert") is True
    assert mailer.send_now(
        "b@y.example", "s", "t", kind="alert") is True
    # Alert pool (half of 4) is full; auth mail still sends.
    assert mailer.send_now(
        "c@y.example", "s", "t", kind="alert") is False
    assert mailer.send_now(
        "d@y.example", "s", "t", kind="reset") is True


def test_webhook_host_cap_across_datasets(client, db, monkeypatch):
    first = _webhook_dataset(db)
    second_id = make_dataset(db)
    store.upsert_dataset_settings(
        db, second_id,
        {"webhook_url": "https://hooks.example.com/other"})
    second = store.get_dataset(db, second_id)
    monkeypatch.setattr(webhook_hourly, "WEBHOOK_HOST_HOURLY_CAP", 2)
    monkeypatch.setattr(
        netguard, "post_https_json", lambda *a, **k: 200)
    alert = {"id": 1, "rule": "r", "message": "m"}
    assert monitor.dispatch_webhook(db, first, alert)["ok"]
    assert monitor.dispatch_webhook(db, second, alert)["ok"]
    blocked = monitor.dispatch_webhook(db, first, alert)
    assert blocked["error_type"] == "host_capped"


def test_ops_page_shows_mail_guard_counts(client, db):
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1 WHERE username = 'owner'")
    page = client.get("/admin/ops").get_data(as_text=True)
    assert "Mail this process: sent" in page
    assert "stopped by daily cap" in page
    assert "stopped by circuit breaker" in page


def test_caddy_snippet_caps_body_and_audit_doc():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    snippet = open(
        os.path.join(root, "deploy", "caddy-snippet")).read()
    assert "request_body" in snippet and "max_size 8MB" in snippet
    audit = open(
        os.path.join(root, "docs", "hidden-cost-audit.md")).read()
    for risk in ("Spend caps", "Accessibility", "Access tests",
                 "Consent", "Self-triggering"):
        assert risk in audit
    assert "gap" in audit.lower() and "owner" in audit.lower()
