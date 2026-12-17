"""Track AU: export pagination, rollup, queue visibility.

The account export accepts a date range and per-list page
parameters with stable newest-first ordering, so a truncated
list is retrievable in full across pages. A top-level
truncation summary names every list the file does not fully
contain, nested lists included. The dataset page shows the
refill queue order and shared-slot grouping, and orphan refill
slots expire after 180 days with an audit entry.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import account_export
import monitor
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel", "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {
            "name": "sku", "type": "string",
            "allowed": ["a", "b"],
            "severity_rules": {"allowed": "warning"},
        },
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_WEBHOOK_SYNC", "1")


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post(
        "/register",
        data={"username": "owner", "password": "password123"},
    )
    return c


@pytest.fixture
def db(app, client):
    return app.config["DB_PATH"]


def owner_id(db):
    return store.get_user(db, "owner")["id"]


def make_dataset(db, name="orders"):
    return store.create_dataset(db, owner_id(db), name, CONTRACT)


def run_file(db, dataset_id, text="order_id,channel,sku\n1,web,a\n"):
    return monitor.execute_run(
        db, store.get_dataset(db, dataset_id), text, "data.csv",
        source="manual",
    )


def sql(db, statement, params=()):
    with sqlite3.connect(db) as conn:
        conn.execute(statement, params)


def shrink(monkeypatch, name, size):
    monkeypatch.setitem(store.EXPORT_PAGE_SIZES, name, size)


def test_runs_pagination_stable_and_complete(db, monkeypatch):
    monkeypatch.setattr(account_export, "EXPORT_MAX_RUNS_PER_DATASET", 2)
    shrink(monkeypatch, "runs", 2)
    dataset_id = make_dataset(db)
    run_ids = [run_file(db, dataset_id)[0] for _ in range(5)]
    pages = []
    for page in (1, 2, 3):
        data = store.export_account(
            db, owner_id(db), pages={"runs": page})
        dataset = data["datasets"][0]
        assert dataset["runs_page"] == page
        assert dataset["runs_page_size"] == 2
        assert dataset["runs_total"] == 5
        pages.append([r["id"] for r in dataset["runs"]])
    # Newest first across pages, oldest first inside a page, no
    # overlap and no gaps: the union is every run exactly once.
    flat = [run_id for page in pages for run_id in page]
    assert sorted(flat) == sorted(run_ids)
    assert len(set(flat)) == 5
    assert pages[0] == sorted(run_ids)[-2:]
    assert pages[2] == [min(run_ids)]
    first = store.export_account(db, owner_id(db))
    assert first["datasets"][0]["runs_has_more"] is True
    last = store.export_account(
        db, owner_id(db), pages={"runs": 3})
    assert last["datasets"][0]["runs_has_more"] is False


def test_audit_pagination_and_rollup(db, monkeypatch):
    monkeypatch.setattr(account_export, "EXPORT_MAX_AUDIT_EVENTS", 2)
    shrink(monkeypatch, "audit_log", 2)
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    for i in range(3):
        sql(db, "INSERT INTO audit_log"
                " (actor_user_id, event_type, summary,"
                "  metadata_json, created_at)"
                " VALUES (?, 'test_event', 'Test', '{}',"
                "  '2026-01-01T00:00:00+00:00')",
            (owner_id(db),))
    data = store.export_account(db, owner_id(db))
    assert data["export_schema_version"] == 5
    assert data["export_page_sizes"]["audit_log"] == 2
    assert data["any_truncated"] is True
    summary = {
        entry["list"]: entry
        for entry in data["truncation_summary"]
    }
    assert summary["audit_log"]["included"] == 2
    assert summary["audit_log"]["total"] == data["audit_log_total"]
    assert summary["audit_log"]["has_more"] is True
    page2 = store.export_account(
        db, owner_id(db), pages={"audit_log": 2})
    ids1 = {e["id"] for e in data["audit_log"]}
    ids2 = {e["id"] for e in page2["audit_log"]}
    assert ids1.isdisjoint(ids2)
    assert page2["audit_log_page"] == 2


def test_rollup_includes_nested_run_violations(db, monkeypatch):
    dataset_id = make_dataset(db)
    run_id, _ = run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,a\n2,reseller,a\n",
    )
    sql(
        db,
        "UPDATE runs SET violation_metadata_json = ? WHERE id = ?",
        ('{"violations_total": 9000,'
         ' "violations_truncated": true}', run_id),
    )
    data = store.export_account(db, owner_id(db))
    nested = [
        e for e in data["truncation_summary"]
        if e["list"] == "run_violations"
    ]
    assert len(nested) == 1
    assert nested[0]["run_id"] == run_id
    assert nested[0]["dataset_id"] == dataset_id
    assert nested[0]["total"] == 9000
    assert nested[0]["included"] < 9000


def test_date_range_bounds_lists_and_totals(db):
    dataset_id = make_dataset(db)
    old_id, _ = run_file(db, dataset_id)
    new_id, _ = run_file(db, dataset_id)
    sql(db, "UPDATE runs SET created_at = ? WHERE id = ?",
        ("2026-01-15T00:00:00+00:00", old_id))
    sql(db, "UPDATE runs SET created_at = ? WHERE id = ?",
        ("2026-06-15T00:00:00+00:00", new_id))
    data = store.export_account(
        db, owner_id(db),
        since="2026-06-01T00:00:00+00:00",
        until="2026-06-30T23:59:59+00:00",
    )
    dataset = data["datasets"][0]
    assert dataset["runs_total"] == 1
    assert [r["id"] for r in dataset["runs"]] == [new_id]
    assert data["export_range"]["since"].startswith("2026-06-01")
    # Audit totals count the range only, not all history.
    assert data["audit_log_total"] == len(data["audit_log"])


def test_export_route_range_pages_and_validation(client, db):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id)
    resp = client.get(
        "/account/export?since=2020-01-01&until=2999-01-01"
        "&runs_page=1&audit_log_page=2")
    assert resp.status_code == 200
    assert "ranged" in resp.headers["Content-Disposition"]
    body = resp.get_json()
    assert body["export_pages"]["audit_log"] == 2
    assert body["export_range"]["since"].startswith("2020-01-01")
    for bad in (
        "/account/export?since=not-a-date",
        "/account/export?since=2026-06-02&until=2026-06-01",
        "/account/export?runs_page=0",
        "/account/export?runs_page=abc",
    ):
        assert client.get(bad).status_code == 400, bad
    full = client.get("/account/export")
    assert full.status_code == 200
    assert "ranged" not in full.headers["Content-Disposition"]


def test_account_page_offers_ranged_export(client):
    body = client.get("/account").get_data(as_text=True)
    assert "Download full export" in body
    assert "Download ranged export" in body
    assert 'name="since"' in body
    assert 'name="runs_page"' in body


def test_refill_queue_order_and_grouping():
    def ack(ack_id, column, rule, created, refill=None,
            active=True):
        return {
            "id": ack_id, "column_name": column, "rule": rule,
            "created_at": created, "last_refill_at": refill,
            "active": active,
        }

    acks = [
        ack(1, "channel", "allowed", "2026-01-01T00:00:00+00:00"),
        ack(2, "channel", "allowed", "2026-03-01T00:00:00+00:00"),
        ack(3, "sku", "allowed", "2026-02-01T00:00:00+00:00",
            refill="2026-04-01T00:00:00+00:00"),
        ack(4, "sku", "allowed", "2026-01-15T00:00:00+00:00",
            active=False),
    ]
    queue = store.ack_refill_queue(acks)
    # channel slot queues by its newest member (the fresh split
    # joins the back), sku slot by its credit stamp; channel
    # never credited but its queue time is earlier.
    assert [s["column_name"] for s in queue] == ["channel", "sku"]
    assert queue[0]["position"] == 1
    assert queue[0]["member_ids"] == [1, 2]
    assert queue[0]["credited"] is False
    assert queue[1]["member_ids"] == [3]
    assert queue[1]["credited"] is True
    # Persisted slot clock can only push a slot back.
    queue = store.ack_refill_queue(
        acks,
        {("channel", "allowed"): "2026-05-01T00:00:00+00:00"},
    )
    assert [s["column_name"] for s in queue] == ["sku", "channel"]
    assert queue[1]["credited"] is True


def test_dataset_page_shows_queue(db, client):
    dataset_id = make_dataset(db)
    run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,partner\n",
    )
    for column, value in (("channel", "partner"),
                          ("sku", "partner")):
        ack_id, error = store.create_warning_acknowledgement(
            db, dataset_id, owner_id(db),
            column_name=column, rule="allowed", value=value)
        assert error is None and ack_id
    body = client.get(
        f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Refill queue order" in body
    assert "refill queue position 1" in body
    assert "refill queue position 2" in body


def test_orphan_slot_expiry_with_audit(db):
    dataset_id = make_dataset(db)
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    old = (now - timedelta(days=181)).isoformat()
    recent = (now - timedelta(days=10)).isoformat()
    sql(db, "INSERT INTO ack_refill_slots"
            " (dataset_id, column_name, rule, queue_time,"
            "  updated_at) VALUES (?, 'channel', 'allowed', ?, ?)",
        (dataset_id, old, old))
    sql(db, "INSERT INTO ack_refill_slots"
            " (dataset_id, column_name, rule, queue_time,"
            "  updated_at) VALUES (?, 'sku', 'allowed', ?, ?)",
        (dataset_id, recent, recent))
    expired = store.expire_orphan_refill_slots(db, now=now)
    assert [e["column_name"] for e in expired] == ["channel"]
    # Idempotent: the recent orphan and the audit stay.
    assert store.expire_orphan_refill_slots(db, now=now) == []
    data = store.export_account(db, owner_id(db))
    events = [e["event_type"] for e in data["audit_log"]]
    assert "acknowledgement_refill_slot_expired" in events
    slots = data["datasets"][0]["acknowledgement_refill_slots"]
    assert [s["column_name"] for s in slots] == ["sku"]


def test_slot_with_members_never_expires(db):
    dataset_id = make_dataset(db)
    run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,a\n",
    )
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db),
        column_name="channel", rule="allowed", value="partner")
    assert error is None and ack_id
    now = datetime(2027, 12, 13, tzinfo=timezone.utc)
    old = (now - timedelta(days=400)).isoformat()
    sql(db, "INSERT INTO ack_refill_slots"
            " (dataset_id, column_name, rule, queue_time,"
            "  updated_at) VALUES (?, 'channel', 'allowed', ?, ?)",
        (dataset_id, old, old))
    assert store.expire_orphan_refill_slots(db, now=now) == []


def test_single_dataset_export_reaches_every_run(db, client,
                                                  monkeypatch):
    monkeypatch.setattr(account_export, "EXPORT_MAX_RUNS_PER_DATASET", 2)
    shrink(monkeypatch, "runs", 2)
    first = make_dataset(db, "first")
    second = make_dataset(db, "second")
    for _ in range(3):
        run_file(db, first)
    second_runs = [run_file(db, second)[0] for _ in range(3)]
    resp = client.get(
        f"/account/export?dataset_id={second}&runs_page=2")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["export_dataset_id"] == second
    assert [d["id"] for d in body["datasets"]] == [second]
    assert [r["id"] for r in body["datasets"][0]["runs"]] == [
        min(second_runs)]
    assert client.get(
        "/account/export?dataset_id=999999").status_code == 400
    assert client.get(
        "/account/export?run_page=2").status_code == 400
