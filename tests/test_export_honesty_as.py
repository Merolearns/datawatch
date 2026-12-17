"""Track AS: export honesty and slot monotonicity.

Every capped export list carries included vs total counts and
a truncation flag, including snapshot history, acknowledgements,
webhook deliveries, audit log, and per-run violations. The
refill queue clock persists per rule identity, so removing or
reactivating members cannot restore an older queue time, and
a never-credited sleeper cannot jump ahead of the current
credit cycle. Existing owners get a one-time notice that
guard and digest numbers changed, dismissible and audited.
"""

import sqlite3
from decimal import Decimal

import pytest

import account_export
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


def sql(db, statement, params=()):
    with sqlite3.connect(db) as conn:
        conn.execute(statement, params)


# --- Export truncation flags ---


def test_export_flags_every_capped_list(db, monkeypatch):
    monkeypatch.setattr(account_export, "EXPORT_MAX_ACKS_PER_DATASET", 2)
    monkeypatch.setattr(
        account_export, "EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET", 2
    )
    monkeypatch.setattr(
        account_export, "WEBHOOK_LOG_KEEP_PER_DATASET", 2)
    monkeypatch.setattr(account_export, "EXPORT_MAX_AUDIT_EVENTS", 2)
    dataset_id = make_dataset(db)
    run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,partner\n"
        "2,reseller,a\n3,wholesale,a\n",
    )
    ack_ids = [
        acknowledge(
            db, dataset_id, column_name="channel",
            rule="allowed", value=value,
        )
        for value in ("partner", "reseller", "wholesale")
    ]
    for ack_id in ack_ids:
        for _ in range(2):
            sql(
                db,
                "INSERT INTO ack_snapshot_history"
                " (acknowledgement_id, kind, event, basis_json,"
                "  window_days, operative_date, created_at)"
                " VALUES (?, 'review', 'review_deadline_set',"
                "  NULL, 30, NULL, '2026-01-01T00:00:00+00:00')",
                (ack_id,),
            )
    for _ in range(3):
        sql(
            db,
            "INSERT INTO webhook_deliveries"
            " (dataset_id, alert_id, is_test, outcome,"
            "  http_status, error_type, attempts, created_at)"
            " VALUES (?, NULL, 0, 'delivered', 200, NULL, 1,"
            "  '2026-01-01T00:00:00+00:00')",
            (dataset_id,),
        )
    export = store.export_account(db, owner_id(db))
    dataset = export["datasets"][0]
    assert dataset["warning_acknowledgements_total"] == 3
    assert dataset["warning_acknowledgements_included"] == 2
    assert dataset["warning_acknowledgements_truncated"] is True
    assert len(dataset["warning_acknowledgements"]) == 2
    assert (
        dataset["acknowledgement_snapshot_history_total"] == 6
    )
    assert (
        dataset["acknowledgement_snapshot_history_included"]
        == 2
    )
    assert (
        dataset["acknowledgement_snapshot_history_truncated"]
        is True
    )
    assert dataset["webhook_deliveries_total"] == 3
    assert dataset["webhook_deliveries_included"] == 2
    assert dataset["webhook_deliveries_truncated"] is True
    assert export["audit_log_total"] >= 3
    assert export["audit_log_included"] == 2
    assert export["audit_log_truncated"] is True
    assert export["audit_log"][0]["event_type"]
    assert "metadata" in export["audit_log"][0]
    # Included counts ride along on the older capped lists too.
    assert dataset["runs_included"] == len(dataset["runs"])
    assert (
        dataset["contract_versions_included"]
        == len(dataset["contract_versions"])
    )
    assert export["datasets_included"] == 1
    assert (
        export["measurement_events_included"]
        == len(export["measurement_events"])
    )


def test_export_run_violation_counts(db):
    dataset_id = make_dataset(db)
    run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,partner\n"
        "2,reseller,wholesale\n",
    )
    export = store.export_account(db, owner_id(db))
    run = export["datasets"][0]["runs"][0]
    assert run["violations_included"] >= 1
    assert run["violations_total"] >= run["violations_included"]
    assert run["violations_truncated"] is (
        run["violations_total"] > run["violations_included"]
    )
    assert "violation_metadata_json" not in run


def test_export_not_truncated_when_under_caps(db):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, "order_id,channel,sku\n1,web,a\n")
    export = store.export_account(db, owner_id(db))
    dataset = export["datasets"][0]
    assert dataset["warning_acknowledgements_truncated"] is False
    assert (
        dataset["acknowledgement_snapshot_history_truncated"]
        is False
    )
    assert dataset["webhook_deliveries_truncated"] is False
    assert export["audit_log_truncated"] is False
    assert export["audit_log_included"] == export["audit_log_total"]


# --- Slot monotonicity ---


def competing_matcher(slot_queue_times=None, channel_ack=None):
    # Amount demotion frees one headroom slot; channel and sku
    # excess warnings compete for the refill.
    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        channel_ack or {
            "id": 2, "column_name": "channel",
            "rule": "allowed", "value": "partner",
            "ceiling": 10, "observed_count": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "last_refill_at": "2026-02-01T00:00:00+00:00",
        },
        {"id": 3, "column_name": "sku",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2026-03-01T00:00:00+00:00",
         "last_refill_at": None},
    ]
    matcher = store.warning_acknowledgement_matcher(
        acks, aggregate_cap=3,
        aggregate_deviation_cap=Decimal("10"),
        slot_queue_times=slot_queue_times,
    )
    assert matcher("amount", "sum_equals", None,
                   deviation="50", row=None)
    assert matcher("channel", "allowed", "partner", row=1)
    assert matcher("sku", "allowed", "partner", row=2)
    assert not matcher("channel", "allowed", "partner", row=3)
    assert not matcher("sku", "allowed", "partner", row=4)
    return matcher


def test_persisted_slot_clock_pushes_slot_back():
    # Without a persisted clock the channel slot (credited
    # February) beats sku (created March).
    matcher = competing_matcher()
    _, promoted = matcher.finalize()
    assert promoted == [("channel", "allowed", None, None, 3)]
    # The persisted slot clock says the channel slot was
    # credited in June, after its newest member left; the
    # slot keeps that time and sku wins instead.
    matcher = competing_matcher(
        slot_queue_times={
            ("channel", "allowed"): "2026-06-01T00:00:00+00:00",
        }
    )
    _, promoted = matcher.finalize()
    assert promoted == [("sku", "allowed", None, None, 4)]


def test_sleeper_aging_capped_at_credit_cycle():
    # Channel sleeper created in 2025, never credited; sku
    # credited February 2026. The sleeper stamp is capped at
    # the cycle start (February) instead of 2025, and at that
    # equal queue time the never-credited slot goes first, so
    # the wait is capped, not erased.
    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        {"id": 5, "column_name": "channel",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2025-01-01T00:00:00+00:00",
         "last_refill_at": None},
        {"id": 3, "column_name": "sku",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1,
         "created_at": "2026-01-01T00:00:00+00:00",
         "last_refill_at": "2026-02-01T00:00:00+00:00"},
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
    _, promoted = matcher.finalize()
    assert promoted == [("channel", "allowed", None, None, 3)]


def test_credit_stamps_inactive_member_and_persists_slot(db):
    dataset_id = make_dataset(db)
    run_id, _ = run_file(
        db, dataset_id,
        "order_id,channel,sku\n1,partner,a\n2,reseller,a\n",
    )
    first = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    second = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="reseller",
    )
    # Second member is revoked before the credit lands.
    sql(
        db,
        "UPDATE warning_acknowledgements"
        " SET revoked_at = '2026-01-01T00:00:00+00:00'"
        " WHERE id = ?",
        (second,),
    )

    class FakeMatcher:
        ack_info = {
            first: {"matched": 1, "column": "channel",
                    "rule": "allowed"},
        }
        refill_credited = [first]

    store.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=True
    )
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        stamps = {
            row["id"]: row["last_refill_at"]
            for row in conn.execute(
                "SELECT id, last_refill_at"
                " FROM warning_acknowledgements"
            )
        }
    # The revoked member carries the slot stamp, so if it is
    # ever reactivated it rejoins at the slot time.
    assert stamps[first] is not None
    assert stamps[second] == stamps[first]
    slots = store.ack_refill_slot_times(db, dataset_id)
    assert slots[("channel", "allowed")] == stamps[first]
    # Removing every member does not erase the slot clock.
    sql(
        db,
        "DELETE FROM warning_acknowledgements"
        " WHERE dataset_id = ?",
        (dataset_id,),
    )
    slots = store.ack_refill_slot_times(db, dataset_id)
    assert slots[("channel", "allowed")] == stamps[first]
    # The slot rides in the export.
    export = store.export_account(db, owner_id(db))
    exported = export["datasets"][0][
        "acknowledgement_refill_slots"
    ]
    assert exported[0]["column_name"] == "channel"
    assert exported[0]["queue_time"] == stamps[first]
    # Deleting the dataset deletes the slot.
    assert store.delete_dataset(db, dataset_id, owner_id(db))
    assert store.ack_refill_slot_times(db, dataset_id) == {}


def test_slot_genesis_backfills_from_member_stamps(db):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, "order_id,channel,sku\n1,partner,a\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    sql(
        db,
        "UPDATE warning_acknowledgements"
        " SET last_refill_at = '2026-02-01T00:00:00+00:00'"
        " WHERE id = ?",
        (ack_id,),
    )
    sql(db, "DELETE FROM ack_refill_slots")
    store.init_db(db)
    slots = store.ack_refill_slot_times(db, dataset_id)
    assert slots[("channel", "allowed")] == (
        "2026-02-01T00:00:00+00:00"
    )
    # Idempotent and monotonic: a later persisted clock is
    # never rewound by the genesis pass.
    sql(
        db,
        "UPDATE ack_refill_slots"
        " SET queue_time = '2026-06-01T00:00:00+00:00'",
    )
    store.init_db(db)
    slots = store.ack_refill_slot_times(db, dataset_id)
    assert slots[("channel", "allowed")] == (
        "2026-06-01T00:00:00+00:00"
    )


# --- One-time notice ---


def test_new_owner_gets_no_notice(db, client):
    make_dataset(db)
    assert store.guard_notice_pending(db, owner_id(db)) is False
    page = client.get("/").get_data(as_text=True)
    assert "How we count acknowledged warnings changed" not in page


def test_notice_lifecycle_dismiss_audited(db, client):
    make_dataset(db)
    sql(
        db,
        "UPDATE users SET guard_notice_pending = 1"
        " WHERE id = ?",
        (owner_id(db),),
    )
    page = client.get("/").get_data(as_text=True)
    assert "How we count acknowledged warnings changed" in page
    resp = client.post("/account/guard-notice/dismiss")
    assert resp.status_code == 302
    assert store.guard_notice_pending(db, owner_id(db)) is False
    page = client.get("/").get_data(as_text=True)
    assert "How we count acknowledged warnings changed" not in page
    events = [
        row for row in store.list_audit_log(
            db, actor_user_id=owner_id(db)
        )
        if row["event_type"]
        == "guard_numbers_notice_dismissed"
    ]
    assert len(events) == 1
    # Dismissing again is a no-op with no second audit row.
    client.post("/account/guard-notice/dismiss")
    events = [
        row for row in store.list_audit_log(
            db, actor_user_id=owner_id(db)
        )
        if row["event_type"]
        == "guard_numbers_notice_dismissed"
    ]
    assert len(events) == 1


def test_notice_migration_marks_existing_owners_only(db):
    make_dataset(db)
    store.create_user(db, "newcomer", "hash")
    # Simulate a pre-upgrade database, then upgrade.
    sql(db, "ALTER TABLE users DROP COLUMN guard_notice_pending")
    sql(
        db,
        "ALTER TABLE users DROP COLUMN guard_notice_dismissed_at",
    )
    store.init_db(db)
    assert store.guard_notice_pending(db, owner_id(db)) is True
    newcomer = store.get_user(db, "newcomer")["id"]
    assert store.guard_notice_pending(db, newcomer) is False
    # Re-running the migration never re-arms the notice.
    store.dismiss_guard_notice(db, owner_id(db))
    store.init_db(db)
    assert store.guard_notice_pending(db, owner_id(db)) is False
