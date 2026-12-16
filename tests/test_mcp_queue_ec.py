"""Track EC: zero-key MCP tools + durable job queue."""

import os

import pytest

import jobqueue
import mcp_server
import monitor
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


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")
    app = create_app(db_path=str(tmp_path / "t.db"))
    store.init_db(app.config["DB_PATH"])
    return app.config["DB_PATH"]


def _account(db, username="owner"):
    user_id = store.create_user(db, username, "password123")
    dataset_id = store.create_dataset(
        db, user_id, "orders", CONTRACT)
    raw_key = "dw-test-" + username
    store.create_api_key(db, user_id, "agent", raw_key)
    return user_id, dataset_id, raw_key


def test_mcp_tools_end_to_end(db):
    _user_id, dataset_id, raw_key = _account(db)
    server = mcp_server.DataWatchMCP(
        db, raw_key, allow_writes=True)

    listed = server.call("list_datasets", {})
    assert [d["id"] for d in listed["datasets"]] == [dataset_id]

    checked = server.call(
        "check_file", {"csv_text": CLEAN})
    assert checked["stored"] is False
    assert checked["errors"] == 0

    ingested = server.call(
        "ingest_delivery",
        {"dataset_id": dataset_id, "csv_text": CLEAN})
    assert ingested["score"] == 100
    run_id = ingested["run_id"]

    run = server.call("get_run", {"run_id": run_id})
    assert run["dataset_id"] == dataset_id
    assert run["score"] == 100

    share = server.call(
        "create_share_link",
        {"run_id": run_id, "expires_days": 7})
    assert "/share/" in share["share_url"]

    # JSON-RPC surface: initialize, list, call, error.
    init = mcp_server.handle(server, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"]["name"] == "datawatch"
    tools = mcp_server.handle(server, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in tools["result"]["tools"]]
    assert names == [
        "check_file", "list_datasets", "get_run",
        "create_share_link", "ingest_delivery"]
    bad = mcp_server.handle(server, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "get_run",
                   "arguments": {"run_id": 999999}}})
    assert bad["result"]["isError"] is True


def test_mcp_account_scope_and_key(db):
    _user_id, dataset_id, raw_key = _account(db)
    _other_id, other_dataset, _other_key = _account(
        db, username="other")
    server = mcp_server.DataWatchMCP(db, raw_key)
    with pytest.raises(mcp_server.ToolError):
        server.call(
            "ingest_delivery",
            {"dataset_id": other_dataset,
             "csv_text": CLEAN})
    no_key = mcp_server.DataWatchMCP(db, "")
    with pytest.raises(mcp_server.ToolError) as exc:
        no_key.call("list_datasets", {})
    assert "no AI provider key" in str(exc.value)
    writes_off = mcp_server.DataWatchMCP(db, raw_key)
    with pytest.raises(mcp_server.ToolError):
        writes_off.call(
            "ingest_delivery",
            {"dataset_id": dataset_id, "csv_text": CLEAN})
    readonly = mcp_server.DataWatchMCP(
        db, raw_key, readonly=True, allow_writes=True)
    assert readonly.call("list_datasets", {})["datasets"]
    with pytest.raises(mcp_server.ToolError):
        readonly.call(
            "ingest_delivery",
            {"dataset_id": dataset_id, "csv_text": CLEAN})
    revoked = mcp_server.DataWatchMCP(db, "dw-wrong")
    with pytest.raises(mcp_server.ToolError):
        revoked.call("list_datasets", {})


def test_queue_durability_bounds_and_dead_letter(db):
    job_id = jobqueue.enqueue(
        db, "webhook", 1, {"url": "https://x.example",
                           "payload": {}, "alert_id": 1})
    assert job_id is not None
    # Simulated restart: a fresh claim sees the job.
    job = jobqueue.claim(db)
    assert job["id"] == job_id
    assert job["attempts"] == 1
    # Failure retries with backoff, then dead-letters.
    outcome = jobqueue.fail(db, job, "boom")
    assert outcome == "retry"
    stats = jobqueue.stats(db)
    assert stats["pending"] == 1
    assert stats["dead"] == 0
    # Bound: per-dataset pending cap.
    for _ in range(3):
        assert jobqueue.enqueue(
            db, "fetch", 7, {},
            max_pending_per_dataset=3) is not None
    assert jobqueue.enqueue(
        db, "fetch", 7, {},
        max_pending_per_dataset=3) is None
    # Dedupe returns the existing job.
    first = jobqueue.enqueue(
        db, "fetch", 8, {}, dedupe_key="fetch:8:soon")
    again = jobqueue.enqueue(
        db, "fetch", 8, {}, dedupe_key="fetch:8:soon")
    assert first == again
    # Exhausted attempts dead-letter.
    dead_id = jobqueue.enqueue(
        db, "webhook", 2, {"url": "https://x.example",
                           "payload": {}, "alert_id": 2},
        max_attempts=1)
    claimed = None
    for _ in range(10):
        candidate = jobqueue.claim(db)
        if candidate is None:
            break
        if candidate["id"] == dead_id:
            claimed = candidate
            break
        jobqueue.complete(db, candidate["id"])
    assert claimed is not None
    assert jobqueue.fail(db, claimed, "boom") == "dead"
    assert jobqueue.stats(db)["dead"] == 1


def test_webhook_dispatch_persists_and_drains(db, monkeypatch):
    monkeypatch.delenv("DATAWATCH_WEBHOOK_SYNC", raising=False)
    user_id, dataset_id, _raw = _account(db)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/x"})
    delivered = []
    monkeypatch.setattr(
        monitor, "_deliver_webhook",
        lambda url, payload, **kw: delivered.append(url)
        or {"ok": True, "http_status": 200,
            "error_type": None, "attempts": 1})
    dataset = store.get_dataset(db, dataset_id)
    alert = {"id": 1, "rule": "r", "message": "m"}
    monitor.dispatch_webhook(db, dataset, alert)
    monitor._webhook_queue.join()
    assert delivered == ["https://hooks.example.com/x"]
    stats = jobqueue.stats(db)
    assert stats["done"] >= 1
    assert stats["pending"] == 0


def test_ops_page_shows_queue_and_docs(db, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    app = create_app(db_path=db)
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = app.test_client()
    client.post("/register", data={
        "username": "boss", "password": "password123"})
    # Make the user admin directly in the throwaway DB.
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1"
            " WHERE username = 'boss'")
        conn.commit()
    jobqueue.enqueue(db, "fetch", 1, {})
    page = client.get("/admin/ops")
    assert page.status_code == 200
    assert b"Durable job queue" in page.data
    assert b"dead-letter" in page.data
    docs = open(
        os.path.join(
            os.path.dirname(__file__), "..",
            "docs", "mcp-byo-agent.md")).read()
    assert "No AI provider key" in docs
    assert "DATAWATCH_API_KEY" in docs
    assert "claude mcp add" in docs.lower()
