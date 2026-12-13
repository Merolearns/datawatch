"""Track AR: snapshot history and queue fairness.

Cadence basis snapshots are kept in an append-only history
per acknowledgement, retained after the operative date and
its snapshot clear, shown collapsed on the dataset page and
included in the account export, never carrying acknowledged
values or group names. Refill fairness rotates by rule
identity: acknowledgements sharing a column and rule kind
share one queue slot, credited as a group. Digest guard
totals for deliveries stored before guard reasons existed
include a derived floor from the stored excess detail,
labeled derived.
"""

import json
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
    return store.create_dataset(
        db, owner_id(db), name, PARTNER_CONTRACT
    )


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


def ack_row(db, dataset_id, ack_id):
    rows = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    return next(r for r in rows if r["id"] == ack_id)


def tighten(db, ack_id, **fields):
    assignments = ", ".join(f"{name} = ?" for name in fields)
    with sqlite3.connect(db) as conn:
        conn.execute(
            f"UPDATE warning_acknowledgements SET {assignments}"
            " WHERE id = ?",
            (*fields.values(), ack_id),
        )


def partner_csv(count):
    rows = "\n".join(
        f"{i},partner,a" for i in range(1, count + 1)
    )
    return f"order_id,channel,sku\n{rows}\n"


def provisional_ack(db):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    tighten(db, ack_id, observed_count=None, ceiling=None)
    run_file(db, dataset_id, partner_csv(50))
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["provisional"]
    return dataset_id, ack_id


# --- Snapshot history ---


def test_history_retained_after_rollback(db, client):
    dataset_id, ack_id = provisional_ack(db)
    ack = ack_row(db, dataset_id, ack_id)
    events = [h["event"] for h in ack["snapshot_history"]]
    assert events == ["provisional_recorded"]
    recorded = ack["snapshot_history"][0]
    assert recorded["kind"] == "provisional"
    assert recorded["window_days"] == 14
    assert recorded["basis"]["basis"] == "thin"
    assert recorded["operative_date"] == (
        ack["backfill_provisional_until"]
    )

    ok, error = store.rollback_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert ok, error
    ack = ack_row(db, dataset_id, ack_id)
    # The operative snapshot cleared; the history kept both.
    assert ack["provisional_basis"] is None
    events = [h["event"] for h in ack["snapshot_history"]]
    assert events == [
        "provisional_rolled_back", "provisional_recorded",
    ]
    assert ack["snapshot_history"][0]["window_days"] == 14
    # No acknowledged value anywhere in the history.
    assert "partner" not in json.dumps(
        ack["snapshot_history"]
    )
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "Review window history" in page
    assert "provisional rolled back" in page


def test_history_confirm_and_export(db):
    dataset_id, ack_id = provisional_ack(db)
    ok, error = store.confirm_backfill_acknowledgement(
        db, ack_id, dataset_id, owner_id(db)
    )
    assert ok, error
    ack = ack_row(db, dataset_id, ack_id)
    events = [h["event"] for h in ack["snapshot_history"]]
    assert events == [
        "provisional_confirmed", "provisional_recorded",
    ]
    export = store.export_account(db, owner_id(db))
    dataset = export["datasets"][0]
    history = dataset["acknowledgement_snapshot_history"]
    assert [h["event"] for h in history] == events
    assert history[0]["acknowledgement_id"] == ack_id
    assert "partner" not in json.dumps(history)


def test_review_deadline_history_set_snooze_clear(db):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    tighten(db, ack_id, observed_count=None, ceiling=None)
    basis = {
        "basis": "thin", "interval_days": None,
        "window_days": 30, "capped": False, "floored": True,
        "set_at": "2026-12-13T00:00:00+00:00",
    }
    assert store.set_ack_review_deadline(
        db, ack_id, "2027-01-12T00:00:00+00:00", basis=basis
    )
    ok, _deadline = store.snooze_ack_review_deadline(
        db, ack_id, dataset_id, owner_id(db), "client away"
    )
    assert ok
    ack = ack_row(db, dataset_id, ack_id)
    ack["user_id"] = owner_id(db)
    ack["workspace_id"] = store.get_dataset(
        db, dataset_id
    )["workspace_id"]
    assert store.clear_ack_review_deadline(db, ack)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_basis"] is None
    assert ack["review_deadline_at"] is None
    events = [h["event"] for h in ack["snapshot_history"]]
    assert events == [
        "review_deadline_cleared", "review_snoozed",
        "review_deadline_set",
    ]
    assert ack["snapshot_history"][2]["window_days"] == 30
    assert ack["snapshot_history"][0]["operative_date"]
    # The snooze reason never enters the history.
    assert "client away" not in json.dumps(
        ack["snapshot_history"]
    )


# --- Queue fairness by rule identity ---


def slot_matcher():
    # Ack 2 (channel) credited long ago, ack 4 splits the
    # same channel/allowed slot and was created recently,
    # ack 3 (sku) created in between. Per-record fairness
    # would refill ack 2; the shared slot queues by its
    # latest member time, so sku wins.
    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        {"id": 2, "column_name": "channel",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2026-01-01T00:00:00+00:00",
         "last_refill_at": "2026-02-01T00:00:00+00:00"},
        {"id": 4, "column_name": "channel",
         "rule": "allowed", "value": "reseller",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2026-06-01T00:00:00+00:00",
         "last_refill_at": None},
        {"id": 3, "column_name": "sku",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2026-03-01T00:00:00+00:00",
         "last_refill_at": None},
    ]
    matcher = store.warning_acknowledgement_matcher(
        acks, aggregate_cap=3,
        aggregate_deviation_cap=Decimal("10"),
    )
    assert matcher("amount", "sum_equals", None,
                   deviation="50", row=None)
    assert matcher("channel", "allowed", "partner", row=1)
    assert matcher("sku", "allowed", "partner", row=2)
    assert not matcher("channel", "allowed", "partner", row=3)
    assert not matcher("sku", "allowed", "partner", row=4)
    return matcher


def test_refill_slot_shared_by_rule_identity():
    matcher = slot_matcher()
    demoted, promoted = matcher.finalize()
    assert len(demoted) == 1
    assert promoted == [("sku", "allowed", None, None, 4)]
    assert matcher.refill_credited == [3]


def test_refill_credit_stamps_whole_slot(db):
    dataset_id = make_dataset(db)
    run_id, _ = run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,partner\n"
        "2,reseller,a\n",
    )
    first = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    second = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="reseller",
    )
    other = acknowledge(
        db, dataset_id, column_name="sku", rule="allowed",
        value="partner",
    )

    class FakeMatcher:
        ack_info = {
            first: {"matched": 1, "column": "channel",
                    "rule": "allowed"},
            second: {"matched": 0, "column": "channel",
                     "rule": "allowed"},
            other: {"matched": 0, "column": "sku",
                    "rule": "allowed"},
        }
        refill_credited = [first]

    store.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=True
    )
    assert ack_row(db, dataset_id, first)[
        "last_refill_at"
    ] is not None
    assert ack_row(db, dataset_id, second)[
        "last_refill_at"
    ] is not None
    assert ack_row(db, dataset_id, other)[
        "last_refill_at"
    ] is None


# --- Digest derived guard floor ---


def test_digest_derived_guard_floor_labeled(db, client):
    dataset_id = make_dataset(db)
    run_id, _ = run_file(db, dataset_id, partner_csv(3))
    # Simulate a delivery stored before guard reasons: excess
    # detail with precedence reasons only.
    metadata = {
        "acknowledgement_excess_detail": [
            {"acknowledgement_id": 1, "column": "channel",
             "rule": "allowed", "excess": 2,
             "reasons": {"ceiling": 2}},
        ],
    }
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE runs SET"
            " acknowledgement_excess_warnings = 2,"
            " violation_metadata_json = ? WHERE id = ?",
            (json.dumps(metadata), run_id),
        )
    weekly = digest.weekly_digest(db, owner_id(db))
    totals = weekly["totals"]
    assert totals["acknowledgement_excess_reasons"] == {
        "ceiling": 2
    }
    # Derived floor: at least the precedence guard fired.
    assert totals["acknowledgement_guard_reasons"] == {
        "ceiling": 2
    }
    assert totals["acknowledgement_guard_derived_runs"] == 1
    row = weekly["datasets"][0]
    assert row["acknowledgement_guard_derived_runs"] == 1
    page = client.get("/digest").get_data(as_text=True)
    assert "derived minimum" in page
