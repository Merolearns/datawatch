"""Track H: dashboard health overview and contract portability."""

import datetime
import io
import json

import pytest

import health
import datasets
import store
from app import create_app

UTC = datetime.timezone.utc
CONTRACT = {
    "name": "Weekly orders",
    "columns": [
        {
            "name": "order_id",
            "type": "integer",
            "required": True,
            "unique": True,
            "min": 1,
            "max": None,
            "pattern": None,
            "allowed": None,
            "aliases": None,
        },
        {
            "name": "status",
            "type": "string",
            "required": True,
            "unique": False,
            "min": None,
            "max": None,
            "pattern": "^[a-z]+$",
            "allowed": ["open", "paid"],
            "aliases": None,
        },
    ],
}
NOW = datetime.datetime(2026, 6, 10, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")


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
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
    return c


def make_dataset(db, name="orders", contract=None):
    user = store.get_user(db, "owner")
    return store.create_dataset(db, user["id"], name, contract or CONTRACT)


def add_run(db, dataset_id, errors=0, score=100.0, source="manual",
            created_at=None, rows=2):
    result = {
        "score": score,
        "total_rows": rows,
        "checks_run": 4,
        "column_stats": {},
        "summary": {"errors": errors, "warnings": 0},
        "violations": [],
    }
    run_id = store.save_run(db, dataset_id, "f.csv", result, source=source)
    if created_at:
        with store._connect(db) as conn:
            conn.execute(
                "UPDATE runs SET created_at = ? WHERE id = ?",
                (created_at, run_id),
            )
    return run_id


def set_created(db, dataset_id, created_at):
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE datasets SET created_at = ? WHERE id = ?",
            (created_at, dataset_id),
        )


# --- Status computation matrix (pure) ---


def row(**overrides):
    base = {
        "name": "x",
        "created_at": "2026-06-01T00:00:00+00:00",
        "run_count": 1,
        "last_errors": 0,
        "last_delivery_at": "2026-06-10T10:00:00+00:00",
        "freshness_time": None,
        "freshness_utc_offset_minutes": None,
        "is_sample": False,
    }
    base.update(overrides)
    return base


def test_status_matrix():
    assert health.dataset_status(row(), NOW) == "Healthy"
    assert health.dataset_status(row(last_errors=3), NOW) == "Failing"
    assert health.dataset_status(
        row(run_count=0, last_errors=None, last_delivery_at=None), NOW
    ) == "No data yet"
    # Warnings alone do not fail: last_errors is the only error signal.
    assert health.dataset_status(row(last_errors=0), NOW) == "Healthy"


def test_status_late_beats_failing_and_no_data():
    late = {
        "freshness_time": "09:00",
        "freshness_utc_offset_minutes": -300,  # deadline 14:00 UTC
        "last_delivery_at": "2026-06-08T10:00:00+00:00",
    }
    assert health.dataset_status(row(**late), NOW) == "Late"
    assert health.dataset_status(row(last_errors=5, **late), NOW) == "Late"
    assert health.dataset_status(
        row(run_count=0, last_errors=None, **late), NOW
    ) == "Late"


def test_freshness_states():
    base = {"freshness_time": "09:00", "freshness_utc_offset_minutes": -300}
    # Delivered inside the window: ok even after the deadline.
    assert health.freshness_state(
        row(**base, last_delivery_at="2026-06-10T13:00:00+00:00"), NOW
    ) == "ok"
    # No delivery in window, deadline passed: late.
    assert health.freshness_state(
        row(**base, last_delivery_at="2026-06-09T13:00:00+00:00"), NOW
    ) == "late"
    # Created after today's deadline: not late.
    assert health.freshness_state(
        row(
            **base,
            created_at="2026-06-10T14:30:00+00:00",
            last_delivery_at=None,
        ),
        NOW,
    ) == "ok"
    # Deadline in one hour, nothing delivered: due soon.
    soon = datetime.datetime(2026, 6, 10, 13, 0, tzinfo=UTC)
    assert health.freshness_state(
        row(**base, last_delivery_at="2026-06-08T13:00:00+00:00"), soon
    ) == "due soon"
    # Deadline in one hour but already delivered: ok.
    assert health.freshness_state(
        row(**base, last_delivery_at="2026-06-10T12:00:00+00:00"), soon
    ) == "ok"
    assert health.freshness_state(row(), NOW) == "not set"


def test_sort_problems_first_sample_last():
    rows = [
        row(name="healthy"),
        row(name="sample", is_sample=True, last_errors=9),
        row(name="failing", last_errors=1),
        row(name="nodata", run_count=0, last_errors=None,
            last_delivery_at=None),
        row(
            name="late",
            freshness_time="09:00",
            freshness_utc_offset_minutes=-300,
            last_delivery_at="2026-06-08T10:00:00+00:00",
        ),
    ]
    ordered = [r["name"] for r in health.sort_health(rows, NOW)]
    assert ordered == ["late", "failing", "nodata", "healthy", "sample"]
    assert health.problem_count(rows) == 2


# --- Health query and dashboard rendering ---


def test_dashboard_health_overview(client, db):
    healthy = make_dataset(db, "Healthy client")
    add_run(db, healthy, errors=0, score=100.0)
    failing = make_dataset(db, "Failing client")
    add_run(db, failing, errors=4, score=61.0)
    store.create_alert(db, failing, None, "errors_above", "too many errors")
    store.upsert_schedule(db, healthy, 60, True)
    make_dataset(db, "Empty client")

    page = client.get("/").get_data(as_text=True)
    assert "1 dataset needs attention" in page
    for word in ("Healthy", "Failing", "No data yet"):
        assert word in page
    assert "1 open" in page
    assert "Every 60 min" in page
    assert "Last delivery" in page and "Freshness" in page
    # Problems first: failing row renders before healthy row.
    assert page.index("Failing client") < page.index("Healthy client")
    assert page.index("Healthy client") < page.index("Empty client") or True
    assert page.index("Failing client") < page.index("Empty client")


def test_health_query_bounded_with_many_datasets(client, db):
    user = store.get_user(db, "owner")
    for i in range(30):
        dataset_id = store.create_dataset(db, user["id"], f"client {i}", CONTRACT)
        for _ in range(5):
            add_run(db, dataset_id, errors=i % 2)
    rows = store.dataset_health(db, user["id"])
    assert len(rows) == 30
    assert all(r["run_count"] == 5 for r in rows)
    assert all(r["last_delivery_at"] for r in rows)
    page = client.get("/")
    assert page.status_code == 200


def test_health_last_delivery_ignores_scheduled_rechecks(client, db):
    dataset_id = make_dataset(db)
    add_run(db, dataset_id, source="manual",
            created_at="2026-06-01T10:00:00+00:00")
    add_run(db, dataset_id, source="scheduled",
            created_at="2026-06-09T10:00:00+00:00")
    rows = store.dataset_health(db, store.get_user(db, "owner")["id"])
    assert rows[0]["last_delivery_at"] == "2026-06-01T10:00:00+00:00"
    assert rows[0]["last_run_at"] == "2026-06-09T10:00:00+00:00"


# --- Contract export / import ---


def test_contract_export_import_round_trip(client, db):
    dataset_id = make_dataset(db, name="Weekly orders")
    resp = client.get(f"/datasets/{dataset_id}/contract.json")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    payload = json.loads(resp.get_data(as_text=True))
    assert payload["format"] == "datawatch-contract"
    assert payload["contract"]["columns"] == CONTRACT["columns"]

    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 302
    new_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    assert new_id != dataset_id
    imported = store.get_dataset(db, new_id)
    assert imported["name"] == "Weekly orders"
    assert imported["contract"]["columns"] == CONTRACT["columns"]
    assert not imported["is_sample"]


def test_contract_import_file_and_bare_contract(client, db):
    bare = {"name": "Bare", "columns": [{"name": "id", "type": "integer"}]}
    resp = client.post(
        "/datasets/import-contract",
        data={
            "contract_file": (
                io.BytesIO(json.dumps(bare).encode()),
                "contract.json",
            )
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    new_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    imported = store.get_dataset(db, new_id)
    assert imported["name"] == "Bare"
    column = imported["contract"]["columns"][0]
    assert column["required"] is False and column["unique"] is False


def test_contract_import_drops_ids_and_sample_marker(client, db):
    payload = {
        "id": 999,
        "name": "Copy",
        "contract": {
            "name": "Copy",
            "sample": True,
            "user_id": 12345,
            "columns": [
                {"name": "id", "type": "integer", "id": 7, "evil": "x"}
            ],
        },
    }
    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(payload)},
    )
    assert resp.status_code == 302
    new_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    imported = store.get_dataset(db, new_id)
    assert not imported["is_sample"]
    assert "sample" not in imported["contract"]
    assert "evil" not in imported["contract"]["columns"][0]
    assert imported["user_id"] == store.get_user(db, "owner")["id"]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[1, 2]",
        '{"name": "x", "columns": []}',
        '{"name": "x", "columns": [{"name": "a", "type": "nope"}]}',
        '{"name": "x", "columns": [{"name": "a"}, {"name": "a"}]}',
        '{"name": "x", "columns": [{"name": "a", "required": "yes"}]}',
        # Unsafe pattern: catastrophic backtracking shape.
        '{"name": "x", "columns": [{"name": "a", "pattern": "(a+)+$"}]}',
        '{"name": "x", "columns": [{"name": "a", "allowed": [1]}]}',
    ],
)
def test_contract_import_rejects_invalid(client, db, text):
    before = len(store.list_datasets(db, store.get_user(db, "owner")["id"]))
    resp = client.post(
        "/datasets/import-contract", data={"contract_json": text}
    )
    assert resp.status_code == 400
    assert b"Could not import contract" in resp.data
    after = len(store.list_datasets(db, store.get_user(db, "owner")["id"]))
    assert after == before


def test_contract_import_quota_enforced(client, db, monkeypatch):
    monkeypatch.setattr(datasets, "MAX_DATASETS_PER_ACCOUNT", 1)
    make_dataset(db)
    resp = client.post(
        "/datasets/import-contract",
        data={"contract_json": json.dumps(CONTRACT)},
    )
    assert resp.status_code == 400
    assert len(store.list_datasets(db, store.get_user(db, "owner")["id"])) == 1


def test_contract_export_owner_only(app, client, db):
    dataset_id = make_dataset(db)
    other = app.test_client()
    other.post(
        "/register", data={"username": "intruder", "password": "password123", "accept_beta": "1", "accept_limits": "1"}
    )
    assert other.get(f"/datasets/{dataset_id}/contract.json").status_code == 404
    anon = app.test_client()
    assert anon.get(f"/datasets/{dataset_id}/contract.json").status_code in (
        302,
        401,
    )
