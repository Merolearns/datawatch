"""T2 trust and control: workspaces, contract versions, clone/delete,
retention, account management, legal pages, and https public URLs."""

import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest
from test_app import DATASET_FORM, make_orders_dataset

import monitor
import store
from app import create_app

COL = {
    "name": "code",
    "type": "string",
    "required": True,
    "unique": False,
    "min": None,
    "max": None,
    "pattern": None,
    "allowed": None,
}
CONTRACT = {"name": "codes", "columns": [COL]}
EVIL = {"name": "codes", "columns": [dict(COL, pattern=r"(a|aa)+$")]}
SAFE_CSV = "code\naab\n"
BAD_CSV = "code\n\n"  # one missing required value: a completed run with errors
EVIL_CSV = "code\n" + "a" * 30 + "b\n"


def rows(path, sql, *params):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql, params).fetchall()


def count(path, table, where="1=1", *params):
    return rows(path, f"SELECT COUNT(*) FROM {table} WHERE {where}", *params)[0][0]


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "t.db")
    store.init_db(path)
    return path


def make_app(tmp_path):
    app = create_app(db_path=str(tmp_path / "app.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    return make_app(tmp_path)


def register(client, username="alice", password="password123"):
    resp = client.post("/register", data={"username": username, "password": password, "accept_beta": "1", "accept_limits": "1"})
    assert resp.status_code == 302
    return client


def uid(app, username):
    return store.get_user(app.config["DB_PATH"], username)["id"]


# ---- migration -----------------------------------------------------------------


def legacy_db(tmp_path):
    """A database shaped like c55bbb4 before T2: no workspaces or versions."""
    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            name TEXT NOT NULL, contract_json TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE runs (id INTEGER PRIMARY KEY, dataset_id INTEGER NOT NULL,
            filename TEXT NOT NULL, score REAL NOT NULL, errors INTEGER NOT NULL,
            warnings INTEGER NOT NULL, total_rows INTEGER NOT NULL,
            checks_run INTEGER NOT NULL, column_stats_json TEXT NOT NULL,
            created_at TEXT NOT NULL);
        INSERT INTO users VALUES (1, 'old', 'h', '2026-01-01T00:00:00+00:00');
        INSERT INTO users VALUES (2, 'other', 'h', '2026-01-02T00:00:00+00:00');
        """
    )
    conn.execute(
        "INSERT INTO datasets VALUES (1, 1, 'legacy', ?, '2026-01-01T00:00:00+00:00')",
        (json.dumps(CONTRACT),),
    )
    for i in range(2):
        conn.execute(
            "INSERT INTO runs VALUES (?, 1, 'f.csv', 100, 0, 0, 1, 1, '{}', ?)",
            (i + 1, f"2026-01-0{i + 1}T00:00:00+00:00"),
        )
    conn.commit()
    conn.close()
    return path


def test_legacy_migration_backfills_and_is_idempotent(tmp_path):
    path = legacy_db(tmp_path)
    store.init_db(path)
    epochs = rows(path, "SELECT session_epoch FROM users ORDER BY id")
    store.init_db(path)
    assert rows(path, "SELECT session_epoch FROM users ORDER BY id") == epochs
    assert count(path, "workspaces") == 2
    assert count(path, "workspace_members", "role = 'owner'") == 2
    assert rows(path, "SELECT name FROM workspaces WHERE owner_user_id = 1") == [
        ("Personal",)
    ]
    assert count(path, "contract_versions") == 1
    ds = store.get_dataset(path, 1)
    ws = store.get_personal_workspace(path, 1)
    assert ds["workspace_id"] == ws["id"]
    assert ds["current_contract_version_no"] == 1
    assert ds["retention_max_runs"] is None and ds["retention_days"] is None
    version = store.get_contract_version(path, ds["current_contract_version_id"], 1)
    assert version["contract"] == CONTRACT
    assert {r["contract_version_no"] for r in store.list_runs(path, 1)} == {1}
    assert rows(path, "SELECT session_version FROM users") == [(0,), (0,)]
    assert len(set(epochs)) == 2
    assert all(len(epoch) == 64 for (epoch,) in epochs)
    # Users created after migration still get exactly one workspace.
    new_id = store.create_user(path, "newbie", "h")
    new_epoch = store.get_user_by_id(path, new_id)["session_epoch"]
    assert len(new_epoch) == 64 and (new_epoch,) not in epochs
    store.init_db(path)
    assert rows(path, "SELECT session_epoch FROM users ORDER BY id") == [
        *epochs, (new_epoch,),
    ]
    assert count(path, "workspaces", "owner_user_id = ?", new_id) == 1


def test_create_dataset_creates_workspace_version_and_audit(db):
    user_id = store.create_user(db, "alice", "h")
    assert count(db, "workspace_members", "user_id = ?", user_id) == 1
    # A raw user row without a workspace (legacy shape) gets one on demand.
    rows(
        db,
        "INSERT INTO users (username, password_hash, created_at) VALUES ('raw', 'h', 'x')",
    )
    raw_id = store.get_user(db, "raw")["id"]
    dataset_id = store.create_dataset(db, raw_id, "secret-name", CONTRACT)
    ds = store.get_dataset(db, dataset_id)
    assert ds["workspace_id"] == store.get_personal_workspace(db, raw_id)["id"]
    assert ds["current_contract_version_no"] == 1
    (event,) = store.list_audit_log(db, dataset_id=dataset_id)
    assert event["event_type"] == "contract_created"
    assert event["actor_user_id"] == raw_id
    assert event["metadata"] == {"version_no": 1, "column_count": 1}
    assert "secret-name" not in json.dumps(event)


# ---- versions --------------------------------------------------------------------


def test_edit_creates_immutable_version_and_pins_runs(db):
    alice = store.create_user(db, "alice", "h")
    bob = store.create_user(db, "bob", "h")
    dataset_id = store.create_dataset(db, alice, "codes", CONTRACT)
    v1 = store.get_dataset(db, dataset_id)
    run1, _ = monitor.execute_run(db, v1, SAFE_CSV, "a.csv")

    new_contract = {
        "name": "renamed",
        "columns": [dict(COL, required=False), dict(COL, name="extra")],
    }
    assert store.update_dataset_contract(db, dataset_id, bob, "x", new_contract) is None
    assert (
        store.update_dataset_contract(
            db, dataset_id, alice, "renamed", new_contract, "loosen code"
        )
        == 2
    )
    v2 = store.get_dataset(db, dataset_id)
    assert v2["name"] == "renamed" and v2["contract"] == new_contract
    assert v2["current_contract_version_no"] == 2
    old = store.get_contract_version(db, v1["current_contract_version_id"], alice)
    assert old["contract"] == CONTRACT and old["version_no"] == 1
    assert (
        store.get_contract_version(db, v1["current_contract_version_id"], bob) is None
    )
    run2, _ = monitor.execute_run(db, v2, SAFE_CSV, "b.csv")
    assert store.get_run(db, run1)["contract_version_no"] == 1
    assert store.get_run(db, run2)["contract_version_no"] == 2
    versions = store.list_contract_versions(db, dataset_id, alice)
    assert [v["version_no"] for v in versions] == [2, 1]
    assert versions[0]["change_summary"] == "loosen code"
    assert store.list_contract_versions(db, dataset_id, bob) is None
    (edit,) = store.list_audit_log(db, event_type="contract_edited")
    assert edit["metadata"] == {
        "previous_version_no": 1,
        "new_version_no": 2,
        "columns_added": 1,
        "columns_removed": 0,
        "columns_changed": 1,
        "name_changed": True,
    }
    assert "renamed" not in json.dumps(edit) and "loosen" not in json.dumps(edit)
    # A stale snapshot (v1) run is pinned to v1, not to the current version.
    run3, _ = monitor.execute_run(db, v1, SAFE_CSV, "c.csv")
    assert store.get_run(db, run3)["contract_version_no"] == 1


def test_edit_routes(app, tmp_path):
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    page = client.get(f"/datasets/{dataset_id}/edit")
    assert page.status_code == 200 and b"Save new version" in page.data
    assert b'value="order_id"' in page.data
    bad = client.post(
        f"/datasets/{dataset_id}/edit",
        data=dict(DATASET_FORM, col_pattern=["(a|aa)+$", ""]),
    )
    assert bad.status_code == 400 and b"not allowed" in bad.data
    empty = client.post(f"/datasets/{dataset_id}/edit", data={"col_name": [""]})
    assert empty.status_code == 400
    ok = client.post(
        f"/datasets/{dataset_id}/edit",
        data=dict(DATASET_FORM, dataset_name="orders v2", change_summary="rename"),
    )
    assert ok.status_code == 302
    detail = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "current contract version 2" in detail and "rename" in detail
    assert ">v1</a>" in detail and ">v2</a> (current)" in detail
    # Create still works with the generalized template.
    assert b"Create dataset" in client.get("/datasets/new").data

    other = register(app.test_client(), "mallory")
    assert other.get(f"/datasets/{dataset_id}/edit").status_code == 404
    assert (
        other.post(f"/datasets/{dataset_id}/edit", data=DATASET_FORM).status_code == 404
    )
    assert (
        store.get_dataset(app.config["DB_PATH"], int(dataset_id))["name"] == "orders v2"
    )


def test_run_pages_show_contract_version(app):
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    resp = client.post(f"/datasets/{dataset_id}/run", data={"sample": "clean"})
    assert b"contract v1" in client.get(resp.location).data
    assert b">v1</a>" in client.get(f"/datasets/{dataset_id}").data
    api = client.get(f"/api/datasets/{dataset_id}/runs").get_json()
    assert api[0]["contract_version_no"] == 1


# ---- pattern block ---------------------------------------------------------------


def legacy_unsafe_dataset(db, user):
    dataset_id = store.create_dataset(db, user, "codes", CONTRACT)
    with store._connect(db) as conn:
        conn.execute("UPDATE datasets SET contract_json = ? WHERE id = ?",
                     (json.dumps(EVIL), dataset_id))
    return dataset_id


def test_block_clears_only_after_passing_run_on_edited_contract(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = legacy_unsafe_dataset(db, user)
    _run, result = monitor.execute_run(
        db, store.get_dataset(db, dataset_id), EVIL_CSV, "e.csv"
    )
    assert store.is_pattern_blocked(db, dataset_id)
    assert "Edit the contract" in result["violations"][0]["message"]
    assert "create a new" not in result["violations"][0]["message"]
    # The blocked run is pinned to the version it tried.
    assert store.list_runs(db, dataset_id)[0]["contract_version_no"] == 1

    # Unsafe again: stays blocked, no duplicate block event.
    monitor.execute_run(db, store.get_dataset(db, dataset_id), EVIL_CSV, "e.csv")
    assert len(store.list_audit_log(db, event_type="dataset_blocked")) == 1

    store.update_dataset_contract(db, dataset_id, user, "codes", CONTRACT)
    assert store.is_pattern_blocked(db, dataset_id)  # edit alone does not unblock

    edited = store.get_dataset(db, dataset_id)
    _run, result = monitor.execute_run(db, edited, BAD_CSV, "bad.csv")
    assert result["summary"]["errors"] > 0
    assert store.is_pattern_blocked(db, dataset_id)  # completed but failing

    _run, result = monitor.execute_run(db, edited, SAFE_CSV, "ok.csv")
    assert result["passed"]
    assert not store.is_pattern_blocked(db, dataset_id)
    assert len(store.list_audit_log(db, event_type="dataset_unblocked")) == 1


def test_passing_run_on_stale_version_does_not_unblock(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = store.create_dataset(db, user, "codes", CONTRACT)
    stale = store.get_dataset(db, dataset_id)
    store.set_pattern_blocked(db, dataset_id, True)
    # A real change, so a new version becomes current (an identical
    # save is a no-op and creates no version).
    changed = {"name": "codes", "columns": [dict(COL, pattern="a+")] }
    store.update_dataset_contract(db, dataset_id, user, "codes", changed)
    monitor.execute_run(db, stale, SAFE_CSV, "ok.csv")
    assert store.is_pattern_blocked(db, dataset_id)


def test_unsafe_run_on_stale_version_does_not_block(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = legacy_unsafe_dataset(db, user)
    stale = store.get_dataset(db, dataset_id)
    store.update_dataset_contract(db, dataset_id, user, "codes", CONTRACT)
    run_id, result = monitor.execute_run(db, stale, EVIL_CSV, "e.csv")
    assert result["violations"][0]["rule"] == "pattern"
    assert not store.is_pattern_blocked(db, dataset_id)
    run = store.list_runs(db, dataset_id)[0]
    assert run["id"] == run_id and run["contract_version_no"] == 1


def test_run_without_version_resolves_current(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = legacy_unsafe_dataset(db, user)
    store.update_dataset_contract(db, dataset_id, user, "codes", CONTRACT)
    with store._connect(db) as conn:
        conn.execute("UPDATE datasets SET contract_json = ? WHERE id = ?",
                     (json.dumps(EVIL), dataset_id))
    bare = {"id": dataset_id, "name": "codes", "contract": EVIL}
    monitor.execute_run(db, bare, EVIL_CSV, "e.csv")
    assert store.is_pattern_blocked(db, dataset_id)
    assert store.list_runs(db, dataset_id)[0]["contract_version_no"] == 2


def test_blocked_notice_on_dataset_page(app):
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    store.set_pattern_blocked(app.config["DB_PATH"], int(dataset_id), True)
    body = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Edit the contract to use a simpler pattern" in body


# ---- clone and delete ------------------------------------------------------------


def test_clone_copies_contract_and_pattern_block(db):
    alice = store.create_user(db, "alice", "h")
    bob = store.create_user(db, "bob", "h")
    src = store.create_dataset(db, alice, "codes", CONTRACT)
    store.update_dataset_contract(db, src, alice, "codes", dict(CONTRACT, name="codes"))
    monitor.execute_run(db, store.get_dataset(db, src), SAFE_CSV, "a.csv")
    store.upsert_schedule(db, src, 60, True)
    store.set_alert_rules(db, src, 99, 0)
    store.set_pattern_blocked(db, src, True)

    assert store.clone_dataset(db, src, bob) is None
    clone_id = store.clone_dataset(db, src, alice)
    clone = store.get_dataset(db, clone_id)
    assert clone["name"] == "Copy of codes"
    assert clone["contract"]["columns"] == CONTRACT["columns"]
    assert clone["current_contract_version_no"] == 1
    assert clone["workspace_id"] == store.get_dataset(db, src)["workspace_id"]
    assert clone["pattern_blocked"]
    assert store.list_runs(db, clone_id) == []
    assert store.get_schedule(db, clone_id) is None
    assert store.get_alert_rules(db, clone_id) == {
        "score_below": None,
        "errors_above": None,
        "warnings_above": None,
    }
    assert store.get_last_csv(db, clone_id) is None
    (event,) = store.list_audit_log(db, event_type="contract_cloned")
    assert event["metadata"]["source_dataset_id"] == src

    with pytest.raises(ValueError, match="Dataset name"):
        store.clone_dataset(db, src, alice, "x" * 121)
    named = store.clone_dataset(db, src, alice, "x" * 120)
    assert store.get_dataset(db, named)["name"] == "x" * 120

    store.set_last_csv(db, clone_id, SAFE_CSV, "cached.csv")
    store.upsert_schedule(db, clone_id, 60, True)
    due_at = store.get_schedule(db, clone_id)["next_run_at"]
    assert monitor.run_due_checks(db, now=due_at) == []
    assert store.list_runs(db, clone_id) == []

    store.update_dataset_contract(db, clone_id, alice, clone["name"], CONTRACT)
    assert store.is_pattern_blocked(db, clone_id)
    _, result = monitor.execute_run(db, store.get_dataset(db, clone_id), SAFE_CSV, "ok.csv")
    assert result["passed"]
    assert not store.is_pattern_blocked(db, clone_id)
    assert store.is_pattern_blocked(db, src)


def test_clone_route_isolation(app):
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    resp = client.post(f"/datasets/{dataset_id}/clone", data={"new_name": "twin"})
    assert resp.status_code == 302
    assert b"twin" in client.get(resp.location).data
    other = register(app.test_client(), "mallory")
    assert other.post(f"/datasets/{dataset_id}/clone").status_code == 404


def test_dataset_delete_cascades_and_isolates(app):
    path = app.config["DB_PATH"]
    client = register(app.test_client())
    dataset_id = int(make_orders_dataset(client))
    keep_id = int(make_orders_dataset(client))
    client.post(f"/datasets/{dataset_id}/alert-rules", data={"errors_above": "0"})
    client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    client.post(f"/datasets/{dataset_id}/run", data={"sample": "dirty"})
    client.post(f"/datasets/{keep_id}/run", data={"sample": "dirty"})
    assert count(path, "alerts", "dataset_id = ?", dataset_id) > 0

    other = register(app.test_client(), "mallory")
    assert other.get(f"/datasets/{dataset_id}/delete").status_code == 404
    assert other.post(f"/datasets/{dataset_id}/delete").status_code == 404
    assert store.get_dataset(path, dataset_id) is not None

    confirm = client.get(f"/datasets/{dataset_id}/delete")
    assert confirm.status_code == 200 and b"cannot be undone" in confirm.data
    assert store.get_dataset(path, dataset_id) is not None  # GET deletes nothing
    assert client.post(f"/datasets/{dataset_id}/delete").status_code == 302
    assert store.get_dataset(path, dataset_id) is None
    for table in ("runs", "alerts", "alert_rules", "schedules", "contract_versions"):
        assert count(path, table, "dataset_id = ?", dataset_id) == 0
    assert count(path, "violations", "run_id NOT IN (SELECT id FROM runs)") == 0
    assert count(path, "runs", "dataset_id = ?", keep_id) == 1
    (event,) = store.list_audit_log(path, event_type="dataset_deleted")
    assert event["dataset_id"] == dataset_id and event["metadata"] == {
        "runs_deleted": 1
    }


# ---- retention -------------------------------------------------------------------


def _seed_runs(db, dataset_id, ages_days):
    now = datetime.now(UTC)
    for age in ages_days:
        run_id = store.save_run(
            db,
            dataset_id,
            "f.csv",
            {
                "score": 50,
                "total_rows": 1,
                "checks_run": 1,
                "column_stats": {},
                "summary": {"errors": 1, "warnings": 0},
                "violations": [
                    {"rule": "required", "severity": "error", "message": "m"}
                ],
            },
        )
        store.create_alert(db, dataset_id, run_id, "errors_above", "m")
        rows(
            db,
            "UPDATE runs SET created_at = ? WHERE id = ?",
            (now - timedelta(days=age)).isoformat(),
            run_id,
        )


def test_retention_max_runs_and_days(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = store.create_dataset(db, user, "codes", CONTRACT)
    _seed_runs(db, dataset_id, [10, 5, 3, 1, 0])
    assert store.prune_runs(db, dataset_id) == 0  # keep-all default
    assert store.list_audit_log(db, event_type="retention_pruned") == []

    assert store.set_retention(db, dataset_id, user, max_runs=3)
    assert store.prune_runs(db, dataset_id) == 2
    assert count(db, "runs", "dataset_id = ?", dataset_id) == 3
    assert count(db, "violations") == 3 and count(db, "alerts") == 3

    assert store.set_retention(db, dataset_id, user, days=2)
    assert store.get_dataset(db, dataset_id)["retention_max_runs"] is None
    assert store.prune_runs(db, dataset_id) == 1  # the 3-day-old run
    assert count(db, "runs") == 2 and count(db, "violations") == 2
    events = store.list_audit_log(db, event_type="retention_pruned")
    assert [e["metadata"]["runs_deleted"] for e in events] == [2, 1]
    with pytest.raises(ValueError):
        store.set_retention(db, dataset_id, user, max_runs=1, days=1)


def test_retention_keeps_newest_by_created_then_id(db):
    user = store.create_user(db, "alice", "h")
    dataset_id = store.create_dataset(db, user, "codes", CONTRACT)
    _seed_runs(db, dataset_id, [0, 0])
    rows(db, "UPDATE runs SET created_at = '2026-06-01T00:00:00+00:00'")
    store.set_retention(db, dataset_id, user, max_runs=1)
    store.prune_runs(db, dataset_id)
    assert [r[0] for r in rows(db, "SELECT id FROM runs")] == [2]


def test_scheduler_tick_prunes_blocked_and_unscheduled(db, monkeypatch):
    user = store.create_user(db, "alice", "h")
    a = store.create_dataset(db, user, "a", CONTRACT)
    b = store.create_dataset(db, user, "b", CONTRACT)
    c = store.create_dataset(db, user, "c", CONTRACT)
    for d in (a, b, c):
        _seed_runs(db, d, [3, 2, 1])
        store.set_retention(db, d, user, max_runs=1)
    store.set_pattern_blocked(db, b, True)
    real = store.prune_runs

    def flaky(path, dataset_id, now=None):
        if dataset_id == a:
            raise RuntimeError("boom")
        return real(path, dataset_id, now=now)

    monkeypatch.setattr(monitor.store, "prune_runs", flaky)
    assert monitor.run_due_checks(db) == []
    assert count(db, "runs", "dataset_id = ?", a) == 3  # failed, others continue
    assert count(db, "runs", "dataset_id = ?", b) == 1
    assert count(db, "runs", "dataset_id = ?", c) == 1


def test_retention_route_validation_and_isolation(app):
    path = app.config["DB_PATH"]
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    for _ in range(3):
        client.post(f"/datasets/{dataset_id}/run", data={"sample": "clean"})
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Saving applies immediately and permanently deletes" in page
    assert "their violations and any alerts tied to those runs" in page
    assert "Run retention keeps the stored last file used for scheduled re-checks" in page
    for data in (
        {"retention_mode": "runs", "retention_runs": "0"},
        {"retention_mode": "runs", "retention_runs": "10001"},
        {"retention_mode": "days", "retention_days": "3651"},
        {"retention_mode": "days", "retention_days": "abc"},
        {"retention_mode": "bogus"},
    ):
        resp = client.post(f"/datasets/{dataset_id}/retention", data=data)
        assert resp.status_code == 200 and b'role="alert"' in resp.data
    other = register(app.test_client(), "mallory")
    resp = other.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "runs", "retention_runs": "1"},
    )
    assert resp.status_code == 404
    assert count(path, "runs") == 3
    resp = client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "runs", "retention_runs": "1"},
    )
    assert resp.status_code == 302 and count(path, "runs") == 1  # enforced on save
    client.post(f"/datasets/{dataset_id}/retention", data={"retention_mode": "all"})
    ds = store.get_dataset(path, int(dataset_id))
    assert ds["retention_max_runs"] is None and ds["retention_days"] is None


# ---- account ---------------------------------------------------------------------


def test_account_page(app):
    client = app.test_client()
    assert client.get("/account").status_code == 302
    register(client)
    body = client.get("/account").get_data(as_text=True)
    # No workspace/team claim: personal workspace is schema readiness only.
    assert "alice" in body and "Member since" in body
    assert "Workspace" not in body
    assert "/account/export" in body and "/privacy" in body


def test_change_password(app):
    first = register(app.test_client())
    second = app.test_client()
    second.post("/login", data={"username": "alice", "password": "password123"})
    assert second.get("/account").status_code == 200

    def change(current, new, confirm=None):
        return first.post(
            "/account/password",
            data={
                "current_password": current,
                "new_password": new,
                "confirm_password": new if confirm is None else confirm,
            },
        )

    assert b"Current password is wrong" in change("nope", "newpassword1").data
    assert b"at least 8" in change("password123", "short").data
    assert b"do not match" in change("password123", "newpassword1", "other").data
    assert b"different" in change("password123", "password123").data
    assert change("password123", "newpassword1").status_code == 200

    assert first.get("/account").status_code == 200  # current session kept
    assert second.get("/account").status_code == 302  # other session dropped
    assert second.get("/api/datasets/1/runs").status_code == 401
    fresh = app.test_client()
    assert (
        fresh.post(
            "/login", data={"username": "alice", "password": "password123"}
        ).status_code
        == 200
    )
    assert (
        fresh.post(
            "/login", data={"username": "alice", "password": "newpassword1"}
        ).status_code
        == 302
    )
    (event,) = store.list_audit_log(
        app.config["DB_PATH"], event_type="account_password_changed"
    )
    assert "alice" not in json.dumps(event) and "password1" not in json.dumps(event)


def test_export(app):
    path = app.config["DB_PATH"]
    client = register(app.test_client())
    dataset_id = make_orders_dataset(client)
    client.post(f"/datasets/{dataset_id}/run", data={"sample": "dirty"})
    # A real change: an identical save is a no-op with no version.
    edited_form = dict(DATASET_FORM, col_min=["", "1"])
    client.post(f"/datasets/{dataset_id}/edit", data=edited_form)
    client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    client.post(f"/datasets/{dataset_id}/alert-rules", data={"errors_above": "0"})
    client.post(
        f"/datasets/{dataset_id}/retention",
        data={"retention_mode": "days", "retention_days": "30"},
    )

    resp = client.get("/account/export")
    assert resp.headers["Cache-Control"] == "no-store"
    assert (
        'attachment; filename="datawatch-export.json"'
        == resp.headers["Content-Disposition"]
    )
    raw = resp.get_data(as_text=True)
    data = json.loads(raw)
    assert "exported_at" in data
    assert data["account"]["username"] == "alice"
    assert data["workspace"]["name"] == "Personal"
    (ds,) = data["datasets"]
    assert [v["version_no"] for v in ds["contract_versions"]] == [1, 2]
    assert ds["current_contract_version_no"] == 2
    assert ds["retention"] == {"max_runs": None, "days": 30}
    assert ds["schedule"]["interval_minutes"] == 60
    assert ds["alert_rules"]["errors_above"] == 0
    assert ds["runs"][0]["contract_version_no"] == 1
    assert store.get_last_csv(path, int(dataset_id)) is not None
    for secret in (
        "password_hash",
        "pbkdf2",
        "last_csv_text",
        "order_id,customer_email",
        "session",
        store.get_user(path, "alice")["session_epoch"],
    ):
        assert secret not in raw

    other = register(app.test_client(), "mallory")
    theirs = json.loads(other.get("/account/export").data)
    assert theirs["datasets"] == [] and theirs["account"]["username"] == "mallory"
    assert app.test_client().get("/account/export").status_code == 302


def test_delete_account(app):
    path = app.config["DB_PATH"]
    # bob first, so alice holds the highest user id and SQLite reuses it.
    bob_client = register(app.test_client(), "bob")
    bob_ds = int(make_orders_dataset(bob_client))
    client = register(app.test_client())
    stale = app.test_client()
    stale.post("/login", data={"username": "alice", "password": "password123"})
    # Untouched until after re-registration, to catch user id reuse.
    reuse = app.test_client()
    reuse.post("/login", data={"username": "alice", "password": "password123"})
    alice = uid(app, "alice")
    original = store.get_user_by_id(path, alice)
    dataset_id = int(make_orders_dataset(client))
    client.post(f"/datasets/{dataset_id}/alert-rules", data={"errors_above": "0"})
    client.post(
        f"/datasets/{dataset_id}/schedule",
        data={"interval_minutes": "60", "enabled": "on"},
    )
    client.post(f"/datasets/{dataset_id}/run", data={"sample": "dirty"})

    resp = client.post("/account/delete", data={"password": "wrong", "confirm": "yes"})
    assert resp.status_code == 400 and store.get_user(path, "alice") is not None
    resp = client.post("/account/delete", data={"password": "password123"})
    assert resp.status_code == 400 and store.get_dataset(path, dataset_id) is not None

    resp = client.post(
        "/account/delete", data={"password": "password123", "confirm": "yes"}
    )
    assert resp.status_code == 302 and resp.location.endswith("/")
    assert store.get_user(path, "alice") is None
    for table in ("runs", "alerts", "alert_rules", "schedules", "contract_versions"):
        assert count(path, table, "dataset_id = ?", dataset_id) == 0
    assert count(path, "datasets", "user_id = ?", alice) == 0
    assert count(path, "violations", "run_id NOT IN (SELECT id FROM runs)") == 0
    assert count(path, "workspaces", "owner_user_id = ?", alice) == 0
    assert count(path, "workspace_members", "user_id = ?", alice) == 0
    assert store.get_dataset(path, bob_ds) is not None
    assert store.list_audit_log(path, actor_user_id=alice) == []
    deleted = store.list_audit_log(path, event_type="account_deleted")
    assert len(deleted) == 1 and deleted[0]["actor_user_id"] is None
    assert "alice" not in json.dumps(store.list_audit_log(path))

    assert client.get("/account").status_code == 302
    assert stale.get("/account").status_code == 302
    assert stale.get(f"/api/datasets/{dataset_id}/runs").status_code == 401

    # Same username registers again; the old stale session must not reach it
    # even if SQLite hands out the same user id.
    register(app.test_client())
    assert uid(app, "alice") == alice  # the id really was reused
    rows(path, "UPDATE users SET created_at = ? WHERE id = ?", original["created_at"], alice)
    replacement = store.get_user_by_id(path, alice)
    assert replacement["created_at"] == original["created_at"]
    assert replacement["session_version"] == original["session_version"]
    assert replacement["session_epoch"] != original["session_epoch"]
    assert reuse.get("/account").status_code == 302


def test_password_confirmation_rate_limit(app):
    alice = register(app.test_client())
    bob = register(app.test_client(), "bob")

    def change(client, current, new="newpassword1"):
        return client.post(
            "/account/password",
            data={"current_password": current, "new_password": new,
                  "confirm_password": new},
        )

    # Validation errors after a correct password neither count nor lock.
    for _ in range(6):
        assert b"at least 8" in change(alice, "password123", "short").data
    for _ in range(5):
        assert change(alice, "wrong").status_code == 400
    locked = change(alice, "password123")
    assert locked.status_code == 429 and b"Too many wrong password" in locked.data
    resp = alice.post("/account/delete", data={"password": "password123", "confirm": "yes"})
    assert resp.status_code == 429
    assert store.get_user(app.config["DB_PATH"], "alice") is not None
    # Per user: bob is unaffected.
    assert change(bob, "password123").status_code == 200


def test_correct_confirmation_resets_limit(app):
    client = register(app.test_client())
    for _ in range(4):
        client.post("/account/delete", data={"password": "wrong", "confirm": "yes"})
    assert client.post(
        "/account/password",
        data={"current_password": "password123", "new_password": "x",
              "confirm_password": "x"},
    ).status_code == 400  # correct password, short new one: resets the bucket
    for _ in range(4):
        client.post("/account/delete", data={"password": "wrong", "confirm": "yes"})
    resp = client.post(
        "/account/delete", data={"password": "password123", "confirm": "yes"}
    )
    assert resp.status_code == 302


def test_delete_account_discards_pending_checker_contract(app):
    path = app.config["DB_PATH"]
    client = register(app.test_client())
    store.add_pending_contract(path, "tok", {"name": "x", "columns": []},
                               time.time() + 600, time.time(), 100)
    with client.session_transaction() as sess:
        sess["pending_contract_token"] = "tok"
    assert count(path, "pending_contracts") == 1
    client.post("/account/delete", data={"password": "password123", "confirm": "yes"})
    assert count(path, "pending_contracts") == 0


def test_stale_session_keeps_pending_checker_token(app):
    client = register(app.test_client())
    with client.session_transaction() as sess:
        sess["pending_contract_token"] = "tok"
        sess["session_version"] = 99
    client.get("/")
    with client.session_transaction() as sess:
        assert "user_id" not in sess and sess["pending_contract_token"] == "tok"


def test_session_without_epoch_is_signed_out(app):
    client = register(app.test_client())
    with client.session_transaction() as sess:
        sess.pop("session_epoch")
    assert client.get("/account").status_code == 302


# ---- legal and public URLs -------------------------------------------------------


def test_privacy_and_terms_public_and_linked(app):
    client = app.test_client()
    for path, needle in (
        ("/privacy", "not stored on our server"),
        ("/terms", "free to use during the beta"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert needle in body and "attorney" in body
        assert chr(0x2014) not in body.split("<main")[1].split("</main>")[0]
    for page in ("/", "/register", "/check"):
        body = client.get(page).get_data(as_text=True)
        assert 'href="/privacy"' in body and 'href="/terms"' in body
    assert "agree to the" in client.get("/register").get_data(as_text=True)


def test_public_urls_default_to_https(app):
    client = app.test_client()
    assert b"Sitemap: https://localhost/sitemap.xml" in client.get("/robots.txt").data
    sitemap = client.get(
        "/sitemap.xml", headers={"X-Forwarded-Proto": "http"}
    ).get_data(as_text=True)
    for path in ("/", "/privacy", "/terms"):
        assert f"<loc>https://localhost{path}</loc>" in sitemap
    assert "http://" not in sitemap.replace("http://www.sitemaps.org", "")
    assert b'rel="canonical" href="https://localhost/"' in client.get("/").data
    assert b'href="https://localhost/check"' in client.get("/check").data


def test_public_urls_ignore_unlisted_host(app, monkeypatch):
    monkeypatch.delenv("DATAWATCH_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("DATAWATCH_BASE_URL", raising=False)
    monkeypatch.delenv("DATAWATCH_URL_SCHEME", raising=False)
    client = app.test_client()
    origin = "https://datawatch.40.160.149.104.nip.io"
    for path, expected in (
        ("/sitemap.xml", f"<loc>{origin}/</loc>"),
        ("/robots.txt", f"Sitemap: {origin}/sitemap.xml"),
        ("/", f'rel="canonical" href="{origin}/"'),
        ("/check", f'rel="canonical" href="{origin}/check"'),
    ):
        response = client.get(path, headers={"Host": "evil.example", "X-Forwarded-Host": "forwarded.example"})
        assert response.status_code == 200
        assert expected.encode() in response.data
        assert b"evil.example" not in response.data
        assert b"forwarded.example" not in response.data


def test_public_urls_use_custom_allowed_hosts(app, monkeypatch):
    monkeypatch.delenv("DATAWATCH_BASE_URL", raising=False)
    monkeypatch.setenv("DATAWATCH_URL_SCHEME", "https")
    monkeypatch.setenv("DATAWATCH_ALLOWED_HOSTS", " localhost, Custom.Example , other.example ")
    client = app.test_client()
    # X-Forwarded-Proto stands in for Caddy terminating HTTPS; without it
    # the edge redirect would send this public host to HTTPS first.
    assert b"https://custom.example:8443/sitemap.xml" in client.get(
        "/robots.txt",
        headers={"Host": "custom.example:8443", "X-Forwarded-Proto": "https"},
    ).data
    assert b"https://custom.example/sitemap.xml" in client.get(
        "/robots.txt", headers={"Host": "evil.example"}
    ).data
    monkeypatch.setenv("DATAWATCH_ALLOWED_HOSTS", "127.0.0.1, localhost")
    assert b"https://127.0.0.1/sitemap.xml" in client.get(
        "/robots.txt", headers={"Host": "evil.example"}
    ).data


def test_configured_base_url(app, monkeypatch):
    client = app.test_client()
    monkeypatch.setenv("DATAWATCH_BASE_URL", "https://example.test/")
    assert (
        b"Sitemap: https://example.test/sitemap.xml" in client.get("/robots.txt").data
    )
    assert b"<loc>https://example.test/terms</loc>" in client.get("/sitemap.xml").data
    assert b'href="https://example.test/"' in client.get("/").data
    assert b'href="https://example.test/check"' in client.get("/check").data
    monkeypatch.setenv("DATAWATCH_BASE_URL", "javascript:alert(1)")
    assert b"Sitemap: https://localhost/sitemap.xml" in client.get("/robots.txt").data
    monkeypatch.delenv("DATAWATCH_BASE_URL")
    monkeypatch.setenv("DATAWATCH_URL_SCHEME", "http")
    assert b"Sitemap: http://localhost/sitemap.xml" in client.get("/robots.txt").data
    monkeypatch.setenv("DATAWATCH_URL_SCHEME", "ftp")
    assert b"Sitemap: https://localhost/sitemap.xml" in client.get("/robots.txt").data
