"""Track AG: aggregate acknowledgement cap and deviation bounds.

Per-group ceilings multiply, so total acknowledged warnings in
one delivery are capped per dataset: owner-set, or derived from
the total reviewed volume plus headroom. Cap credit reserves
reviewed volume first and shares headroom by growth, so excess
lands on the acknowledgements that grew, not on whichever
validated last. Acknowledging a numeric aggregate warning also bounds
the deviation accepted: a later deviation past the greater of
twice the observed deviation or that plus one counts again. The
dataset page shows matched volume for the last five deliveries.
"""

import sqlite3

import pytest

import digest
import monitor
import store
from app import create_app

TWO_COLUMN_CONTRACT = {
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
            "name": "region", "type": "string",
            "allowed": ["south", "west"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True},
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
    # client registers the owner user the helpers look up.
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123"})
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


def ack_rows(db, dataset_id):
    return store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )


def audit_events(db):
    with sqlite3.connect(db) as conn:
        return [
            row[0] for row in conn.execute(
                "SELECT event_type FROM audit_log ORDER BY id"
            )
        ]


def two_column_csv(channel_count, region_count):
    rows = ["order_id,channel,region,amount"]
    order_id = 0
    for _ in range(channel_count):
        order_id += 1
        rows.append(f"{order_id},partner,south,10")
    for _ in range(region_count):
        order_id += 1
        rows.append(f"{order_id},web,north,10")
    return "\n".join(rows) + "\n"


def two_acks(db, dataset_id):
    run_file(db, dataset_id, two_column_csv(2, 2))
    acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    acknowledge(
        db, dataset_id, column_name="region", rule="allowed",
        value="north",
    )


# --- Aggregate cap derivation ---


def test_derived_cap_formula():
    one = [{"ceiling": 15, "observed_count": 5}]
    assert store.ack_aggregate_cap_for(None, one) == 15
    two = one + [{"ceiling": 15, "observed_count": 5}]
    # Reviewed volume 10 plus headroom 10 beats one ceiling.
    assert store.ack_aggregate_cap_for(None, two) == 20
    many = [{"ceiling": 100, "observed_count": 50}] * 20
    # Reviewed 1000 plus a quarter headroom.
    assert store.ack_aggregate_cap_for(None, many) == 1250
    legacy = [{"ceiling": None, "observed_count": None}]
    assert store.ack_aggregate_cap_for(None, legacy) is None
    # A mixed set derives no cap either: bounding a legacy
    # unlimited acknowledgement takes an owner-set cap.
    mixed = legacy + [{"ceiling": 12, "observed_count": 2}]
    assert store.ack_aggregate_cap_for(None, mixed) is None
    assert store.ack_aggregate_cap_for(50, mixed) == 50
    # One large ceiling cannot fund growth in other
    # acknowledgements: reviewed 101 plus a quarter is 126,
    # not the large ceiling of 200.
    phantom = [
        {"ceiling": 200, "observed_count": 100},
        {"ceiling": 11, "observed_count": 1},
    ]
    assert store.ack_aggregate_cap_for(None, phantom) == 126
    assert store.ack_aggregate_cap_for(None, []) is None
    assert store.ack_aggregate_cap_for(7, many) == 7


def test_derived_cap_bounds_total_across_acknowledgements(db, client):
    dataset_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    two_acks(db, dataset_id)
    # Each ceiling is 12; the derived dataset cap is 14.
    run_id, result = run_file(db, dataset_id, two_column_csv(10, 10))
    assert result["acknowledged_warnings"] == 14
    assert result["summary"]["warnings"] == 6
    assert result["acknowledgement_excess_warnings"] == 6
    assert result["acknowledgement_aggregate_excess_warnings"] == 6
    assert result["acknowledgement_deviation_excess_warnings"] == 0
    assert result["acknowledgement_aggregate_cap"] == 14
    # Fair allocation: each acknowledgement reviewed 2 and grew
    # to 10, so each keeps 7 of the cap and 3 count again,
    # whoever validated first.
    detail = result["acknowledgement_excess_detail"]
    assert sorted(
        entry["reasons"]["aggregate_cap"] for entry in detail
    ) == [3, 3]
    stats = result["column_stats"]
    assert stats["channel"]["acknowledged_warnings"] == 7
    assert stats["region"]["acknowledged_warnings"] == 7
    assert stats["channel"]["warnings"] == 3
    assert stats["region"]["warnings"] == 3
    stored = store.get_run(db, run_id)
    assert stored["acknowledgement_aggregate_excess_warnings"] == 6
    page = client.get(f"/runs/{run_id}")
    assert b"dataset limit of 14 per delivery" in page.data
    assert b"past the dataset aggregate cap" in page.data
    dataset_page = client.get(f"/datasets/{dataset_id}")
    assert b"Dataset aggregate cap" in dataset_page.data
    assert b"ceilings totalling 24" in dataset_page.data
    assert b"derived default" in dataset_page.data


def test_owner_cap_raise_clear_and_guards(db, client):
    dataset_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    two_acks(db, dataset_id)
    ok, error = store.set_ack_aggregate_cap(
        db, dataset_id, owner_id(db), 5
    )
    assert (ok, error) == (True, None)
    _run_id, result = run_file(db, dataset_id, two_column_csv(10, 10))
    assert result["acknowledged_warnings"] == 5
    assert result["acknowledgement_aggregate_excess_warnings"] == 15
    # Raise through the page form; the next delivery uses it.
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": "30"},
    )
    assert response.status_code == 302
    _run_id, result = run_file(db, dataset_id, two_column_csv(10, 10))
    assert result["acknowledged_warnings"] == 20
    assert result["acknowledgement_aggregate_excess_warnings"] == 0
    # Blank clears back to the derived default.
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/aggregate-cap",
        data={"aggregate_cap": ""},
    )
    assert response.status_code == 302
    assert store.get_dataset(db, dataset_id)["ack_aggregate_cap"] is None
    # Invalid and non-owner sets are refused plainly.
    for bad in (0, -1, True, "30", 100_000_001):
        ok, error = store.set_ack_aggregate_cap(
            db, dataset_id, owner_id(db), bad
        )
        assert not ok and error
    ok, error = store.set_ack_aggregate_cap(db, dataset_id, 999999, 30)
    assert not ok
    events = audit_events(db)
    assert events.count(
        "warning_acknowledgement_aggregate_cap_set"
    ) == 3


def test_legacy_acknowledgements_have_no_derived_cap(db):
    dataset_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    two_acks(db, dataset_id)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET ceiling = NULL, observed_count = NULL"
        )
    _run_id, result = run_file(db, dataset_id, two_column_csv(30, 30))
    assert result["acknowledged_warnings"] == 60
    assert result["acknowledgement_aggregate_cap"] is None


def test_aggregate_cap_in_digest_and_runs_api(db, client):
    dataset_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    two_acks(db, dataset_id)
    run_file(db, dataset_id, two_column_csv(10, 10))
    weekly = digest.weekly_digest(db, owner_id(db))
    assert weekly["totals"][
        "acknowledgement_aggregate_excess_warnings"
    ] == 6
    row = weekly["datasets"][0]
    assert row["acknowledgement_aggregate_excess_total"] == 6
    page = client.get("/digest")
    assert b"past a dataset aggregate cap" in page.data
    runs = client.get(f"/api/datasets/{dataset_id}/runs").get_json()
    assert runs[0]["acknowledgement_aggregate_excess_warnings"] == 6
    assert runs[0]["acknowledgement_deviation_excess_warnings"] == 0


# --- Deviation bounds ---


def sum_csv(total):
    return f"amount\n{total}\n"


def test_sum_deviation_bound_lifecycle(db, client):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, sum_csv(90))
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    ack = ack_rows(db, dataset_id)[0]
    assert ack["observed_deviation"] == "-10"
    assert ack["deviation_bound"] == "20"
    _run_id, result = run_file(db, dataset_id, sum_csv(85))
    assert result["acknowledged_warnings"] == 1
    assert result["summary"]["warnings"] == 0
    run_id, result = run_file(db, dataset_id, sum_csv(70))
    assert result["acknowledged_warnings"] == 0
    assert result["summary"]["warnings"] == 1
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    assert result["acknowledgement_excess_warnings"] == 1
    detail = result["acknowledgement_excess_detail"]
    assert detail[0]["reasons"] == {"deviation": 1}
    assert detail[0]["deviation_bound"] == "20"
    violation = result["violations"][0]
    assert violation["deviation"] == "-30"
    stored = store.get_run(db, run_id)
    assert stored["acknowledgement_deviation_excess_warnings"] == 1
    assert stored["violations"][0]["deviation"] == "-30"
    page = client.get(f"/runs/{run_id}")
    assert b"deviation bound the owner accepted" in page.data
    # Raise through the page form; the same delivery then passes
    # acknowledged.
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements/"
        f"{ack_id}/deviation-bound",
        data={"deviation_bound": "40"},
    )
    assert response.status_code == 302
    _run_id, result = run_file(db, dataset_id, sum_csv(70))
    assert result["acknowledged_warnings"] == 1
    assert (
        "warning_acknowledgement_deviation_bound_raised"
        in audit_events(db)
    )
    dataset_page = client.get(f"/datasets/{dataset_id}")
    assert b"deviation bound 40" in dataset_page.data


def test_deviation_floor_for_small_deviations(db):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, sum_csv("99.5"))
    acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    ack = ack_rows(db, dataset_id)[0]
    assert ack["observed_deviation"] == "-0.5"
    assert ack["deviation_bound"] == "1.5"
    _run_id, result = run_file(db, dataset_id, sum_csv("98.6"))
    assert result["acknowledged_warnings"] == 1
    _run_id, result = run_file(db, dataset_id, sum_csv(98))
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1


def test_deviation_raise_guards(db):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, sum_csv(90))
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    for bad in ("20", "10", "0", "-5", "abc", "10000000000000000"):
        ok, error = store.raise_acknowledgement_deviation_bound(
            db, ack_id, dataset_id, owner_id(db), bad
        )
        assert not ok and error
    ok, _error = store.raise_acknowledgement_deviation_bound(
        db, ack_id, dataset_id, 999999, "40"
    )
    assert not ok
    # A column-rule acknowledgement has no bound to raise.
    other_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    run_file(db, other_id, two_column_csv(1, 0))
    plain_id = acknowledge(
        db, other_id, column_name="channel", rule="allowed",
        value="partner",
    )
    ok, error = store.raise_acknowledgement_deviation_bound(
        db, plain_id, other_id, owner_id(db), "40"
    )
    assert not ok and "no deviation bound" in error


def test_balance_and_total_band_deviations(db):
    balance = aggregate_contract(
        {"kind": "balance", "left": "debit", "right": "credit"},
        columns=[
            {"name": "debit", "type": "number", "required": True},
            {"name": "credit", "type": "number", "required": True},
        ],
    )
    dataset_id = make_dataset(db, balance, "ledger")
    run_file(db, dataset_id, "debit,credit\n90,100\n")
    acknowledge(
        db, dataset_id, column_name="debit", rule="balance",
        value=None,
    )
    assert ack_rows(db, dataset_id)[0]["deviation_bound"] == "20"
    _run_id, result = run_file(db, dataset_id, "debit,credit\n60,100\n")
    assert result["acknowledgement_deviation_excess_warnings"] == 1

    band = aggregate_contract(
        {"kind": "total_band", "column": "amount",
         "min": 100, "max": 200}
    )
    band_id = make_dataset(db, band, "band")
    run_file(db, band_id, sum_csv(90))
    acknowledge(
        db, band_id, column_name="amount", rule="total_band",
        value=None,
    )
    ack = ack_rows(db, band_id)[0]
    assert ack["observed_deviation"] == "-10"
    # Below the band by 15 is inside the bound. Above the band
    # is a sign flip from the accepted shortfall and counts
    # again even inside the bound, as does below by 60.
    _run_id, result = run_file(db, band_id, sum_csv(85))
    assert result["acknowledged_warnings"] == 1
    _run_id, result = run_file(db, band_id, sum_csv(215))
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    _run_id, result = run_file(db, band_id, sum_csv(260))
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    assert result["violations"][0]["deviation"] == "60"


GROUP_CONTRACT = {
    "name": "sales",
    "columns": [
        {"name": "location", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ],
    "cross_rules": [
        {
            "kind": "group_sum_equals", "column": "amount",
            "group_by": "location", "expected": 100,
            "expected_groups": ["north", "south"],
            "severity": "warning",
        },
    ],
}


def test_group_sum_deviation_per_group(db):
    dataset_id = make_dataset(db, GROUP_CONTRACT, "sales")
    run_file(db, dataset_id, "location,amount\nnorth,90\nsouth,100\n")
    acknowledge(
        db, dataset_id, column_name="location",
        rule="group_sum_equals", value=None, group="north",
    )
    ack = ack_rows(db, dataset_id)[0]
    assert ack["observed_deviation"] == "-10"
    assert ack["deviation_bound"] == "20"
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nnorth,85\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 1
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nnorth,60\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1
    # North missing entirely is a different failure mode with no
    # numeric deviation; it resurfaces under the bounded ack.
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1


def test_missing_group_acknowledgement_bounds_later_deviation(db):
    dataset_id = make_dataset(db, GROUP_CONTRACT, "sales")
    run_file(db, dataset_id, "location,amount\nsouth,100\n")
    acknowledge(
        db, dataset_id, column_name="location",
        rule="group_sum_equals", value=None, group="north",
    )
    ack = ack_rows(db, dataset_id)[0]
    assert ack["observed_deviation"] == "0"
    assert ack["deviation_bound"] == "1"
    # The same non-numeric failure stays acknowledged; only a
    # numeric deviation past the bound counts again.
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 1
    assert result["acknowledgement_deviation_excess_warnings"] == 0
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nnorth,99.5\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 1
    _run_id, result = run_file(
        db, dataset_id, "location,amount\nnorth,90\nsouth,100\n"
    )
    assert result["acknowledged_warnings"] == 0
    assert result["acknowledgement_deviation_excess_warnings"] == 1


def test_legacy_acknowledgement_has_no_deviation_guard(db):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, sum_csv(90))
    acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET observed_deviation = NULL, deviation_bound = NULL"
        )
    _run_id, result = run_file(db, dataset_id, sum_csv(1))
    assert result["acknowledged_warnings"] == 1
    assert result["acknowledgement_deviation_excess_warnings"] == 0


def test_deviation_excess_in_digest(db, client):
    dataset_id = make_dataset(db, SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, sum_csv(90))
    acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    run_file(db, dataset_id, sum_csv(70))
    weekly = digest.weekly_digest(db, owner_id(db))
    assert weekly["totals"][
        "acknowledgement_deviation_excess_warnings"
    ] == 1
    page = client.get("/digest")
    assert b"past a deviation bound" in page.data


# --- Matched trend ---


def test_matched_trend_last_five_deliveries(db, client):
    dataset_id = make_dataset(db, TWO_COLUMN_CONTRACT)
    run_file(db, dataset_id, two_column_csv(2, 0))
    acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    for count in (3, 1, 4, 0, 2, 5):
        run_file(db, dataset_id, two_column_csv(count, 0))
    ack = ack_rows(db, dataset_id)[0]
    assert ack["matched_trend"] == [1, 4, 0, 2, 5]
    assert ack["last_matched_count"] == 5
    page = client.get(f"/datasets/{dataset_id}")
    assert b"matched last deliveries: 1, 4, 0, 2, 5" in page.data
    # Deleting the dataset removes the history with it.
    assert store.delete_dataset(db, dataset_id, owner_id(db))
    with sqlite3.connect(db) as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM ack_matched_history"
        ).fetchone()[0]
    assert remaining == 0
