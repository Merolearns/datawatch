"""Track AI: legacy acknowledgement backfill, per-group deviation
bounds, and materiality.

Acknowledgements made before the growth and deviation guards
record the standard guards from the next delivery, judged under
the old unlimited terms, with an owner alert and audit entry.
The owner can set explicit limits first. A whole-rule group-sum
acknowledgement bounds each observed group by its own deviation;
unobserved groups get the floor bound only. A materiality
percentage of the expected total widens the bound when larger.
"""

import json
import sqlite3

import pytest

import monitor
import store
from app import create_app

PARTNER_CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel", "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
    ],
}


def aggregate_contract(rule, columns=None):
    return {
        "name": "ledger",
        "columns": columns or [
            {"name": "amount", "type": "number", "required": True},
        ],
        "cross_rules": [{**rule, "severity": "warning"}],
    }


SUM_CONTRACT = aggregate_contract(
    {"kind": "sum_equals", "column": "amount", "expected": 100}
)

GROUP_CONTRACT = aggregate_contract(
    {
        "kind": "group_sum_equals",
        "column": "amount",
        "group_by": "location",
        "expected": 100,
    },
    columns=[
        {"name": "location", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ],
)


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
def db(app, client):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post(
        "/register",
        data={"username": "owner", "password": "password123"},
    )
    return c


def owner_id(db):
    return store.get_user(db, "owner")["id"]


def make_dataset(db, contract, name="orders"):
    return store.create_dataset(db, owner_id(db), name, contract)


def run_file(db, dataset_id, text, source="manual"):
    return monitor.execute_run(
        db, store.get_dataset(db, dataset_id), text, "data.csv",
        source=source,
    )


def acknowledge(db, dataset_id, **kwargs):
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), **kwargs
    )
    assert error is None
    return ack_id


def ack_row(db, dataset_id):
    return store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )[0]


def partner_csv(count):
    rows = "\n".join(f"{i},partner" for i in range(1, count + 1))
    return f"order_id,channel\n{rows}\n"


def make_legacy(db, ack_id, **fields):
    assignments = ", ".join(f"{name} = NULL" for name in fields)
    with sqlite3.connect(db) as conn:
        conn.execute(
            f"UPDATE warning_acknowledgements SET {assignments}"
            " WHERE id = ?",
            (ack_id,),
        )


def alerts(db):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM alerts ORDER BY id"
            )
        ]


def audit_events(db):
    with sqlite3.connect(db) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT event_type FROM audit_log ORDER BY id"
            )
        ]


# --- Legacy backfill ---


def test_backfill_records_ceiling_and_alerts(db, client):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(
        db, ack_id, observed_count=1, ceiling=1
    )
    # The backfill delivery is judged unlimited, then guards
    # record from what it matched.
    _run_id, result = run_file(db, dataset_id, partner_csv(50))
    assert result["acknowledged_warnings"] == 50
    ack = ack_row(db, dataset_id)
    assert ack["observed_count"] == 50
    assert ack["ceiling"] == 100
    assert ack["backfilled_at"] is not None
    backfill_alerts = [
        a for a in alerts(db) if a["rule"] == "ack_backfilled"
    ]
    assert len(backfill_alerts) == 1
    assert "covers up to 100" in backfill_alerts[0]["message"]
    assert "partner" not in backfill_alerts[0]["message"]
    assert (
        audit_events(db).count(
            "warning_acknowledgement_backfilled"
        )
        == 1
    )
    # From the next delivery the ceiling binds.
    _run_id, result = run_file(db, dataset_id, partner_csv(101))
    assert result["acknowledged_warnings"] == 100
    assert result["acknowledgement_excess_warnings"] == 1
    # Backfill fires once.
    assert len([
        a for a in alerts(db) if a["rule"] == "ack_backfilled"
    ]) == 1


def test_backfill_deviation_bound(db):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount\n90\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    make_legacy(
        db, ack_id, observed_count=1, ceiling=1,
        observed_deviation=1, deviation_bound=1,
    )
    _run_id, result = run_file(db, dataset_id, "amount\n1\n")
    assert result["acknowledged_warnings"] == 1
    ack = ack_row(db, dataset_id)
    assert ack["observed_deviation"] == "-99"
    assert ack["deviation_bound"] == "198"
    assert ack["ceiling"] == 11
    _run_id, result = run_file(db, dataset_id, "amount\n-150\n")
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1


def test_owner_sets_explicit_limits_before_backfill(db, client):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount\n90\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    make_legacy(
        db, ack_id, observed_count=1, ceiling=1,
        observed_deviation=1, deviation_bound=1,
    )
    ok, error = store.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, owner_id(db), 5
    )
    assert ok and error is None
    ok, error = store.raise_acknowledgement_deviation_bound(
        db, ack_id, dataset_id, owner_id(db), "500"
    )
    assert ok and error is None
    _run_id, result = run_file(db, dataset_id, "amount\n1\n")
    assert result["acknowledged_warnings"] == 1
    ack = ack_row(db, dataset_id)
    # Owner values kept; only the missing observed volume fills.
    assert ack["ceiling"] == 5
    assert ack["deviation_bound"] == "500"
    assert ack["observed_count"] == 1


def test_scheduled_recheck_does_not_backfill(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, observed_count=1, ceiling=1)
    run_file(db, dataset_id, partner_csv(3), source="scheduled")
    ack = ack_row(db, dataset_id)
    assert ack["ceiling"] is None
    assert ack["backfilled_at"] is None


def test_backfill_zero_matched_still_records(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, observed_count=1, ceiling=1)
    run_file(db, dataset_id, "order_id,channel\n1,web\n")
    ack = ack_row(db, dataset_id)
    assert ack["observed_count"] == 0
    assert ack["ceiling"] == 10


# --- Per-group deviation bounds ---


def test_per_group_deviation_bounds(db):
    dataset_id = make_dataset(db, GROUP_CONTRACT, "sales")
    # north off by 50, south off by 2.
    run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,98\n",
    )
    acknowledge(
        db, dataset_id, column_name="amount",
        rule="group_sum_equals", value=None,
    )
    ack = ack_row(db, dataset_id)
    bounds = json.loads(ack["deviation_bounds_by_group"])
    assert bounds["north"] == {"observed": "-50", "bound": "100"}
    assert bounds["south"] == {"observed": "-2", "bound": "4"}
    # South growing to off by 30 resurfaces even though the
    # whole-rule bound (100) would have covered it.
    _run_id, result = run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,70\n",
    )
    assert result["acknowledged_warnings"] == 1
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    # An unobserved group gets the floor bound only.
    _run_id, result = run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,98\neast,90\n",
    )
    assert result["acknowledged_warnings"] == 2
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    _run_id, result = run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,98\neast,99.5\n",
    )
    assert result["acknowledged_warnings"] == 3


def test_raise_deviation_bound_lifts_per_group(db):
    dataset_id = make_dataset(db, GROUP_CONTRACT, "sales")
    run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,98\n",
    )
    ack_id = acknowledge(
        db, dataset_id, column_name="amount",
        rule="group_sum_equals", value=None,
    )
    ok, error = store.raise_acknowledgement_deviation_bound(
        db, ack_id, dataset_id, owner_id(db), "200"
    )
    assert ok and error is None
    bounds = json.loads(
        ack_row(db, dataset_id)["deviation_bounds_by_group"]
    )
    assert bounds["south"]["bound"] == "200"
    _run_id, result = run_file(
        db, dataset_id,
        "location,amount\nnorth,50\nsouth,70\n",
    )
    assert result["acknowledged_warnings"] == 2


# --- Materiality ---


def test_materiality_widens_bound(db, client):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount\n90\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None, materiality_percent="50",
    )
    ack = ack_row(db, dataset_id)
    assert ack["materiality_percent"] == "50"
    assert ack["deviation_bound"] == "20"
    # Deviation 40 exceeds the recorded bound 20 but is within
    # 50 percent of the expected 100.
    _run_id, result = run_file(db, dataset_id, "amount\n60\n")
    assert result["acknowledged_warnings"] == 1
    # Deviation 60 exceeds both.
    _run_id, result = run_file(db, dataset_id, "amount\n40\n")
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    # Clearing materiality restores the recorded bound alone.
    ok, error = store.set_acknowledgement_materiality(
        db, ack_id, dataset_id, owner_id(db), ""
    )
    assert ok and error is None
    _run_id, result = run_file(db, dataset_id, "amount\n60\n")
    assert result["acknowledged_warnings"] == 0
    page = client.get(f"/datasets/{dataset_id}")
    assert b"Materiality % of expected" in page.data


def test_materiality_validation(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    _ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db),
        column_name="channel", rule="allowed", value="partner",
        materiality_percent="5",
    )
    assert error and "materiality" in error.lower()
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger2")
    run_file(db, dataset_id, "amount\n90\n")
    for bad in ("0", "-1", "1001", "abc"):
        _ack_id, error = store.create_warning_acknowledgement(
            db, dataset_id, owner_id(db),
            column_name="amount", rule="sum_equals", value=None,
            materiality_percent=bad,
        )
        assert error, bad


def test_expected_total_persisted_on_violation(db):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_id, _result = run_file(db, dataset_id, "amount\n90\n")
    run = store.get_run(db, run_id)
    violation = [
        v for v in run["violations"] if v["rule"] == "sum_equals"
    ][0]
    assert violation["deviation"] == "-10"
    assert violation["expected"] == "100"
