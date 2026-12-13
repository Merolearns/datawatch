"""Track AL: backfill provisional confirm, aggregate deviation
cap, and forced-review deadlines.

Guards recorded from one delivery stay provisional for 14 days
with confirm, adjust, and rollback actions; silence
auto-confirms with an alert. Total acknowledged absolute
deviation per delivery is capped per dataset. Legacy
acknowledgements on scheduled-only datasets get a 30-day
review deadline, a 7-day warning, and then pause on scheduled
re-checks until explicit limits or a real delivery.
"""

import datetime
import sqlite3
from decimal import Decimal

import pytest

import digest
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

TWO_SUM_CONTRACT = {
    "name": "ledger",
    "columns": [
        {"name": "amount", "type": "number", "required": True},
        {"name": "tax", "type": "number", "required": True},
    ],
    "cross_rules": [
        {"kind": "sum_equals", "column": "amount",
         "expected": 100, "severity": "warning"},
        {"kind": "sum_equals", "column": "tax",
         "expected": 100, "severity": "warning"},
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


def ack_row(db, dataset_id, ack_id=None):
    rows = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    if ack_id is None:
        return rows[0]
    return next(r for r in rows if r["id"] == ack_id)


def partner_csv(count):
    rows = "\n".join(f"{i},partner" for i in range(1, count + 1))
    return f"order_id,channel\n{rows}\n"


def make_legacy(db, ack_id, *fields):
    assignments = ", ".join(f"{name} = NULL" for name in fields)
    with sqlite3.connect(db) as conn:
        conn.execute(
            f"UPDATE warning_acknowledgements SET {assignments}"
            " WHERE id = ?",
            (ack_id,),
        )


def alerts(db, rule=None):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM alerts ORDER BY id"
            )
        ]
    if rule:
        rows = [r for r in rows if r["rule"] == rule]
    return rows


def audit_events(db):
    with sqlite3.connect(db) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT event_type FROM audit_log ORDER BY id"
            )
        ]


def backfilled_partner(db, count=50):
    """Legacy partner ack backfilled from a delivery of count."""
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, "observed_count", "ceiling")
    run_file(db, dataset_id, partner_csv(count))
    return dataset_id, ack_id


# --- Provisional lifecycle ---


def test_backfill_is_provisional_and_confirmable(db, client):
    dataset_id, ack_id = backfilled_partner(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] == 100
    assert ack["provisional"] is True
    assert ack["backfill_provisional_until"] is not None
    backfill_alerts = alerts(db, "ack_backfilled")
    assert "provisional" in backfill_alerts[0]["message"]
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "provisional limits, confirm by" in page
    assert "Confirm recorded limits" in page
    assert "Roll back to unlimited" in page
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/backfill-confirm"
    )
    assert response.status_code == 302
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["provisional"] is False
    assert ack["backfill_provisional_until"] is None
    assert ack["backfill_confirmed_at"] is not None
    assert ack["ceiling"] == 100
    assert (
        "warning_acknowledgement_backfill_confirmed"
        in audit_events(db)
    )
    # Confirming twice is a plain error, not a silent no-op.
    ok, error = store.confirm_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert not ok and "no provisional" in error


def test_adjust_lowers_recorded_limits_and_confirms(db, client):
    dataset_id, ack_id = backfilled_partner(db)
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/backfill-adjust",
        data={"ceiling": "60"},
    )
    assert response.status_code == 302
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] == 60
    assert ack["provisional"] is False
    assert (
        "warning_acknowledgement_backfill_adjusted"
        in audit_events(db)
    )
    _run_id, result = run_file(db, dataset_id, partner_csv(61))
    assert result["acknowledged_warnings"] == 60
    assert result["acknowledgement_excess_warnings"] == 1


def test_adjust_validation(db):
    dataset_id, ack_id = backfilled_partner(db)
    ok, error = store.adjust_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert not ok and "Enter a ceiling" in error
    ok, error = store.adjust_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db), ceiling=0
    )
    assert not ok and "whole number" in error
    ok, error = store.adjust_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db),
        deviation_bound="5",
    )
    assert not ok and "no deviation bound" in error
    # Still provisional after failed adjustments.
    assert ack_row(db, dataset_id, ack_id)["provisional"]


def test_rollback_restores_unlimited_and_sticks(db, client):
    dataset_id, ack_id = backfilled_partner(db)
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/backfill-rollback"
    )
    assert response.status_code == 302
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] is None
    assert ack["observed_count"] is None
    assert ack["backfilled_at"] is None
    assert ack["backfill_declined_at"] is not None
    assert (
        "warning_acknowledgement_backfill_rolled_back"
        in audit_events(db)
    )
    # Later deliveries do not re-record what was rejected.
    _run_id, result = run_file(db, dataset_id, partner_csv(500))
    assert result["acknowledged_warnings"] == 500
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] is None
    assert len(alerts(db, "ack_backfilled")) == 1
    # Setting an explicit limit re-engages the guards.
    ok, error = store.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, owner_id(db), 600
    )
    assert ok and error is None
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] == 600
    assert ack["backfill_declined_at"] is None


def test_auto_confirm_after_provisional_window(db):
    dataset_id, ack_id = backfilled_partner(db)
    now = datetime.datetime.now(datetime.timezone.utc)
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=13)
    )
    assert not [
        a for a in created
        if a["rule"] == "ack_backfill_auto_confirmed"
    ]
    assert ack_row(db, dataset_id, ack_id)["provisional"]
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=15)
    )
    auto = [
        a for a in created
        if a["rule"] == "ack_backfill_auto_confirmed"
    ]
    assert len(auto) == 1
    assert "auto-confirmed" in auto[0]["message"]
    assert "partner" not in auto[0]["message"]
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["backfill_provisional_until"] is None
    assert ack["backfill_confirmed_at"] is not None
    assert (
        "warning_acknowledgement_backfill_auto_confirmed"
        in audit_events(db)
    )
    # Once only.
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=16)
    )
    assert not [
        a for a in created
        if a["rule"] == "ack_backfill_auto_confirmed"
    ]


def test_provisional_excess_wording(db, client):
    dataset_id, _ack_id = backfilled_partner(db)
    store.set_alert_rules(db, dataset_id, None, None, 0)
    run_id, result = run_file(db, dataset_id, partner_csv(101))
    assert result["acknowledgement_excess_warnings"] == 1
    assert (
        result["acknowledgement_provisional_excess_warnings"]
        == 1
    )
    detail = result["acknowledgement_excess_detail"]
    assert detail[0]["provisional"] is True
    warning_alerts = alerts(db, "warnings_above")
    assert warning_alerts
    assert "provisional" in warning_alerts[-1]["message"]
    page = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert "provisional recorded limits were exceeded" in page


# --- Aggregate deviation cap ---


def ack_dict(**kwargs):
    base = {
        "id": 1, "column_name": "amount", "rule": "sum_equals",
        "value": None, "group_value": None,
        "rule_fingerprint": None, "ceiling": 11,
        "observed_count": 1, "deviation_bound": "20",
        "observed_deviation": "-10",
        "deviation_bounds_by_group": None,
        "materiality_percent": None,
    }
    base.update(kwargs)
    return base


def test_aggregate_deviation_cap_derivation():
    one = [ack_dict()]
    # Single acknowledgement keeps its own bound.
    assert store.ack_aggregate_deviation_cap_for(
        None, one
    ) == Decimal(20)
    two = [ack_dict(), ack_dict(id=2, column_name="tax")]
    # Bounds total 40; derived cap is four fifths, below the
    # sum of maxima so it can bind.
    assert store.ack_aggregate_deviation_cap_for(
        None, two
    ) == Decimal(32)
    # Owner cap wins, legacy included.
    legacy = [ack_dict(deviation_bound=None)]
    assert store.ack_aggregate_deviation_cap_for(
        "30", legacy
    ) == Decimal(30)
    # No derived cap while a legacy numeric ack is in force.
    assert store.ack_aggregate_deviation_cap_for(
        None, two + legacy
    ) is None
    # Materiality widens by expected total, so no fixed
    # derived cap can honor it.
    assert store.ack_aggregate_deviation_cap_for(
        None, [ack_dict(materiality_percent="50")]
    ) is None
    # No numeric acknowledgements, no cap.
    assert store.ack_aggregate_deviation_cap_for(
        None, [ack_dict(rule="allowed")]
    ) is None
    # Per-group bounds sum.
    grouped = [
        ack_dict(
            rule="group_sum_equals", group_value=None,
            deviation_bound="20",
            deviation_bounds_by_group=(
                '{"a": {"observed": "-10", "bound": "20"},'
                ' "b": {"observed": "-5", "bound": "11"}}'
            ),
        ),
        ack_dict(id=2, column_name="tax"),
    ]
    # (20 + 11) + 20 = 51; four fifths is 40.8.
    assert store.ack_aggregate_deviation_cap_for(
        None, grouped
    ) == Decimal("40.8")


def two_sum_acks(db):
    dataset_id = make_dataset(db, TWO_SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount,tax\n90,90\n")
    amount_ack = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    tax_ack = acknowledge(
        db, dataset_id, column_name="tax", rule="sum_equals",
        value=None,
    )
    return dataset_id, amount_ack, tax_ack


def test_aggregate_deviation_cap_owner_set(db, client):
    dataset_id, _a, _t = two_sum_acks(db)
    ok, error = store.set_ack_aggregate_deviation_cap(
        db, dataset_id, owner_id(db), "30"
    )
    assert ok and error is None
    # Each deviation is 20, inside its own bound of 20, but
    # the total 40 passes the dataset cap of 30: one counts
    # again under the aggregate deviation reason.
    run_id, result = run_file(
        db, dataset_id, "amount,tax\n80,80\n"
    )
    assert result["acknowledged_warnings"] == 1
    assert (
        result[
            "acknowledgement_aggregate_deviation_excess_warnings"
        ]
        == 1
    )
    assert (
        result["acknowledgement_aggregate_deviation_cap"]
        == "30"
    )
    assert result["acknowledgement_excess_warnings"] == 1
    reasons = result["acknowledgement_excess_detail"][0][
        "reasons"
    ]
    assert reasons == {"aggregate_deviation_cap": 1}
    page = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert "aggregate deviation cap" in page
    totals = digest.weekly_digest(db, owner_id(db))["totals"]
    assert (
        totals[
            "acknowledgement_aggregate_deviation_excess_warnings"
        ]
        == 1
    )
    assert (
        "warning_acknowledgement_aggregate_deviation_cap_set"
        in audit_events(db)
    )
    cap_alerts = alerts(db, "ack_aggregate_deviation_cap")
    assert len(cap_alerts) == 1
    assert "largest count as warnings again" in (
        cap_alerts[0]["message"]
    )
    # First bite only per cap value: a repeat delivery does
    # not re-alert.
    run_file(db, dataset_id, "amount,tax\n80,80\n")
    assert len(alerts(db, "ack_aggregate_deviation_cap")) == 1


def test_aggregate_deviation_cap_largest_first(db):
    dataset_id, amount_ack, tax_ack = two_sum_acks(db)
    # Widen both bounds so only the aggregate cap binds.
    for ack_id in (amount_ack, tax_ack):
        ok, error = (
            store.raise_acknowledgement_deviation_bound(
                db, ack_id, dataset_id, owner_id(db), "100"
            )
        )
        assert ok and error is None
    ok, error = store.set_ack_aggregate_deviation_cap(
        db, dataset_id, owner_id(db), "28"
    )
    assert ok and error is None
    # Deviations 5 and 25 total 30 over a cap of 28: the
    # largest resurfaces, the small one stays acknowledged.
    _run_id, result = run_file(
        db, dataset_id, "amount,tax\n95,75\n"
    )
    assert result["acknowledged_warnings"] == 1
    detail = result["acknowledgement_excess_detail"]
    assert len(detail) == 1
    assert detail[0]["column"] == "tax"
    assert detail[0]["reasons"] == {
        "aggregate_deviation_cap": 1
    }


def test_aggregate_deviation_cap_validation(db, client):
    dataset_id, _a, _t = two_sum_acks(db)
    ok, error = store.set_ack_aggregate_deviation_cap(
        db, dataset_id, owner_id(db), "0"
    )
    assert not ok and "above 0" in error
    ok, error = store.set_ack_aggregate_deviation_cap(
        db, dataset_id, owner_id(db), "not-a-number"
    )
    assert not ok
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        "/aggregate-deviation-cap",
        data={"aggregate_deviation_cap": "25"},
    )
    assert response.status_code == 302
    dataset = store.get_dataset(db, dataset_id)
    assert dataset["ack_aggregate_deviation_cap"] == "25"
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        "/aggregate-deviation-cap",
        data={"aggregate_deviation_cap": ""},
    )
    assert response.status_code == 302
    dataset = store.get_dataset(db, dataset_id)
    assert dataset["ack_aggregate_deviation_cap"] is None


# --- Forced-review deadline ---


def scheduled_only_legacy(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, "observed_count", "ceiling")
    store.upsert_schedule(db, dataset_id, 60, True)
    return dataset_id, ack_id


def test_review_deadline_lifecycle_and_pause(db, client):
    dataset_id, ack_id = scheduled_only_legacy(db)
    now = datetime.datetime.now(datetime.timezone.utc)
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now
    )
    assert [
        a for a in created
        if a["rule"] == "ack_review_deadline_set"
    ]
    ack = ack_row(db, dataset_id, ack_id)
    deadline = datetime.datetime.fromisoformat(
        ack["review_deadline_at"]
    )
    assert 29 <= (deadline - now).days <= 30
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "review deadline" in page
    # Warning 7 days before, once.
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=24)
    )
    assert [
        a for a in created
        if a["rule"] == "ack_review_warning"
    ]
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=25)
    )
    assert not [
        a for a in created
        if a["rule"] == "ack_review_warning"
    ]
    # Past the deadline: paused alert once, scheduled
    # re-checks no longer acknowledge.
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=31)
    )
    assert [
        a for a in created
        if a["rule"] == "ack_review_paused"
    ]
    assert (
        "warning_acknowledgement_review_paused"
        in audit_events(db)
    )
    # Simulate the deadline having passed in wall-clock time
    # for the run path.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ? WHERE id = ?",
            (
                (
                    now - datetime.timedelta(days=1)
                ).isoformat(),
                ack_id,
            ),
        )
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_paused"] is True
    _run_id, result = run_file(
        db, dataset_id, partner_csv(3), source="scheduled"
    )
    assert result["acknowledged_warnings"] == 0
    assert result["summary"]["warnings"] == 3
    # A real delivery applies it unlimited and backfills,
    # clearing the deadline and starting provisional review.
    _run_id, result = run_file(db, dataset_id, partner_csv(3))
    assert result["acknowledged_warnings"] == 3
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["ceiling"] == 13
    assert ack["review_deadline_at"] is None
    assert ack["provisional"] is True


def test_review_deadline_only_scheduled_only(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    store.upsert_dataset_settings(
        db, dataset_id,
        {"source_url": "https://example.com/data.csv"},
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now
    )
    assert not [
        a for a in created
        if a["rule"].startswith("ack_review")
    ]
    assert ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ] is None


def test_explicit_limits_clear_review_pause(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    now = datetime.datetime.now(datetime.timezone.utc)
    monitor.evaluate_acknowledgement_alerts(db, now=now)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ? WHERE id = ?",
            (
                (
                    now - datetime.timedelta(days=1)
                ).isoformat(),
                ack_id,
            ),
        )
    assert ack_row(db, dataset_id, ack_id)["review_paused"]
    ok, error = store.raise_acknowledgement_ceiling(
        db, ack_id, dataset_id, owner_id(db), 50
    )
    assert ok and error is None
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_deadline_at"] is None
    assert ack["review_paused"] is False
    _run_id, result = run_file(
        db, dataset_id, partner_csv(3), source="scheduled"
    )
    assert result["acknowledged_warnings"] == 3


def test_provisional_reminder_before_auto_confirm(db):
    dataset_id, ack_id = backfilled_partner(db)
    now = datetime.datetime.now(datetime.timezone.utc)
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=10)
    )
    assert not [
        a for a in created
        if a["rule"] == "ack_backfill_provisional_reminder"
    ]
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=12)
    )
    reminders = [
        a for a in created
        if a["rule"] == "ack_backfill_provisional_reminder"
    ]
    assert len(reminders) == 1
    assert "if you do nothing" in reminders[0]["message"]
    # Once only.
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now + datetime.timedelta(days=13)
    )
    assert not [
        a for a in created
        if a["rule"] == "ack_backfill_provisional_reminder"
    ]


def test_rollback_does_not_escape_forced_review(db):
    dataset_id, ack_id = backfilled_partner(db)
    ok, error = store.rollback_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert ok and error is None
    store.upsert_schedule(db, dataset_id, 60, True)
    now = datetime.datetime.now(datetime.timezone.utc)
    created = monitor.evaluate_acknowledgement_alerts(
        db, now=now
    )
    assert [
        a for a in created
        if a["rule"] == "ack_review_deadline_set"
    ]
    assert ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ] is not None


def test_adjust_never_raises_a_group_bound(db):
    dataset_id = make_dataset(db, TWO_SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount,tax\n90,90\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
        value=None,
    )
    make_legacy(
        db, ack_id, "observed_count", "ceiling",
        "observed_deviation", "deviation_bound",
    )
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET deviation_bounds_by_group = ? WHERE id = ?",
            (
                '{"a": {"observed": "-1", "bound": "2"},'
                ' "b": {"observed": "-40", "bound": "80"}}',
                ack_id,
            ),
        )
    run_file(db, dataset_id, "amount,tax\n90,90\n")
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["provisional"] is True
    ok, error = store.adjust_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db),
        deviation_bound="50",
    )
    assert ok and error is None
    ack = ack_row(db, dataset_id, ack_id)
    bounds = store._parse_deviation_bounds_by_group(
        ack["deviation_bounds_by_group"]
    )
    # Group a keeps its tighter bound; only b is capped.
    assert bounds["a"][1] == Decimal(2)
    assert bounds["b"][1] == Decimal(50)
