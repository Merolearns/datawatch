"""Track O: alert threshold suggestions and weekly digest view."""

import datetime

import pytest

import digest
import store
import suggestions
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}
NOW = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc)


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
    c.post("/register", data={"username": "owner", "password": "password123"})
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


def iso(days_ago, hour=10):
    return (NOW - datetime.timedelta(days=days_ago)).replace(
        hour=hour
    ).isoformat()


# --- Suggestion math (pure) ---


def deliveries(scores, errors=None):
    errors = errors or [0] * len(scores)
    return [
        {"score": score, "errors": error}
        for score, error in zip(scores, errors)
    ]


def test_suggestion_needs_minimum_deliveries():
    result = suggestions.threshold_suggestions(deliveries([100.0] * 4))
    assert result == {"enough": False, "deliveries": 4, "minimum": 5}


def test_suggestion_perfect_history():
    result = suggestions.threshold_suggestions(deliveries([100.0] * 10))
    assert result["enough"] is True
    assert result["score_below"] == 99.0
    assert result["errors_above"] == 0


def test_suggestion_percentiles_and_outlier():
    # 10 deliveries: one bad outlier at 50, rest 95..100.
    scores = [50.0, 95.0, 96.0, 97.0, 98.0, 98.0, 99.0, 99.0, 100.0, 100.0]
    errors = [40, 3, 2, 2, 1, 1, 0, 0, 0, 0]
    result = suggestions.threshold_suggestions(deliveries(scores, errors))
    # Linear-interpolation p10 of 10 values sits 0.9 of the way from
    # the outlier (50) to the next score (95): 90.5. One bad day does
    # not tune the threshold to catastrophe.
    assert result["score_p10"] == 90.5
    assert result["score_below"] == 89.5
    # p90 errors interpolates between 3 and the 40 outlier: 6.7,
    # rounded up for the integer threshold.
    assert result["errors_p90"] == 6.7
    assert result["errors_above"] == 7
    assert result["median_score"] == 98.0


def test_suggestion_window_caps_at_30():
    scores = [100.0] * 30 + [10.0] * 10
    result = suggestions.threshold_suggestions(deliveries(scores))
    assert result["deliveries"] == 30
    assert result["score_below"] == 99.0


def test_suggestion_score_floor():
    result = suggestions.threshold_suggestions(deliveries([0.5] * 5))
    assert result["score_below"] == 0.0


# --- Suggestion on the dataset page and apply flow ---


def test_dataset_page_suggestion_and_prefill(client, db):
    dataset_id = make_dataset(db)
    for _ in range(6):
        add_run(db, dataset_id, errors=0, score=100.0)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Suggested from your last 6 deliveries" in page
    assert "Fill the form with these values" in page
    # Prefill fills the form but saves nothing.
    page = client.get(
        f"/datasets/{dataset_id}?suggest=1"
    ).get_data(as_text=True)
    assert 'name="score_below" id="score_below" value="99.0"' in page
    assert 'name="errors_above" id="errors_above" value="0"' in page
    assert store.get_alert_rules(db, dataset_id) == {
        "score_below": None,
        "errors_above": None,
        "warnings_above": None,
    }
    # Submitting the prefilled values is what saves them.
    client.post(
        f"/datasets/{dataset_id}/alert-rules",
        data={"score_below": "99.0", "errors_above": "0"},
    )
    assert store.get_alert_rules(db, dataset_id) == {
        "score_below": 99.0,
        "errors_above": 0,
        "warnings_above": None,
    }


def test_dataset_page_not_enough_history(client, db):
    dataset_id = make_dataset(db)
    add_run(db, dataset_id)
    add_run(db, dataset_id, source="scheduled")
    add_run(db, dataset_id, source="scheduled")
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    # Scheduled re-checks do not count toward the minimum.
    assert "need at least 5 deliveries" in page
    assert "this dataset has 1" in page


def test_sample_dataset_gets_no_suggestion(client, db):
    sample_contract = {**CONTRACT, "sample": True}
    dataset_id = make_dataset(db, name="Sample", contract=sample_contract)
    for _ in range(6):
        add_run(db, dataset_id)
    page = client.get(f"/datasets/{dataset_id}").get_data(as_text=True)
    assert "Suggested from your last" not in page
    assert "Threshold suggestions need" not in page


# --- Weekly digest ---


def test_digest_aggregation(client, db):
    orders = make_dataset(db, name="orders")
    invoices = make_dataset(db, name="invoices")
    # Orders: 3 deliveries this week, scores 90 -> 95 -> 100.
    add_run(db, orders, score=90.0, errors=2, created_at=iso(6))
    add_run(db, orders, score=95.0, errors=1, created_at=iso(3))
    run_id = add_run(db, orders, score=100.0, errors=0, created_at=iso(1))
    # Old delivery and a scheduled re-check do not count.
    add_run(db, orders, score=10.0, errors=9, created_at=iso(20))
    add_run(db, orders, score=100.0, source="scheduled", created_at=iso(1))
    # Invoices: one failing delivery this week.
    add_run(db, invoices, score=80.0, errors=4, created_at=iso(2))
    # Alert fired this week, and one old alert.
    store.create_alert(db, orders, run_id, "score_below", "low")
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE alerts SET created_at = ? WHERE dataset_id = ?",
            (iso(1), orders),
        )
    store.create_alert(db, invoices, None, "errors_above", "many")
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE alerts SET created_at = ? WHERE dataset_id = ?",
            (iso(30), invoices),
        )
    # Share link opened this week.
    link_id = store.create_share_link(
        db, run_id, "test-token", iso(-7)
    )
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE share_links SET last_opened_at = ?, open_count = 3"
            " WHERE id = ?",
            (iso(1), link_id),
        )

    user = store.get_user(db, "owner")
    result = digest.weekly_digest(db, user["id"], now=NOW)
    totals = result["totals"]
    assert totals["datasets"] == 2
    assert totals["deliveries"] == 4
    assert totals["alerts_fired"] == 1
    assert totals["share_links_opened"] == 1
    assert totals["failing"] == 1
    assert totals["healthy"] == 1
    # Failing sorts first.
    assert result["datasets"][0]["name"] == "invoices"
    orders_row = result["datasets"][1]
    assert orders_row["deliveries"] == 3
    assert orders_row["avg_score"] == 95.0
    assert orders_row["trend"] == 10.0
    assert orders_row["alerts_fired"] == 1
    assert orders_row["share_links_opened"] == 1
    invoices_row = result["datasets"][0]
    assert invoices_row["trend"] is None
    assert invoices_row["alerts_fired"] == 0


def test_digest_excludes_sample(client, db):
    sample_contract = {**CONTRACT, "sample": True}
    sample_id = make_dataset(db, name="Sample", contract=sample_contract)
    add_run(db, sample_id, created_at=iso(1))
    user = store.get_user(db, "owner")
    result = digest.weekly_digest(db, user["id"], now=NOW)
    assert result["totals"]["datasets"] == 0
    assert result["totals"]["deliveries"] == 0


def test_digest_page_empty_and_populated(client, db):
    page = client.get("/digest").get_data(as_text=True)
    assert "No datasets yet" in page
    assert "Nothing is emailed" in page
    dataset_id = make_dataset(db)
    page = client.get("/digest").get_data(as_text=True)
    assert "No deliveries" in page
    assert "Not enough deliveries" in page
    add_run(db, dataset_id, score=100.0)
    page = client.get("/digest").get_data(as_text=True)
    assert "orders" in page and "Healthy" in page


def test_digest_owner_only(app, client, db):
    make_dataset(db)
    anon = app.test_client()
    resp = anon.get("/digest")
    assert resp.status_code in (301, 302)
    other = app.test_client()
    other.post(
        "/register", data={"username": "intruder", "password": "password123"}
    )
    page = other.get("/digest").get_data(as_text=True)
    assert "orders" not in page
    assert "No datasets yet" in page
