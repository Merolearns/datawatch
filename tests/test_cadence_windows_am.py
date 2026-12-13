"""Track AM: cadence-aware acknowledgement windows.

Provisional and forced-review windows scale to twice the
median delivery interval plus three days (floored, capped),
with the owner-stated expected interval as fallback. Review
deadlines snooze once with a reason; archiving stops
scheduling, alerts, and deadlines; deviation demotion frees
aggregate-cap headroom that refills deterministically; run
pages disclose every guard that fired; deadlines clear when
a dataset stops being scheduled-only.
"""

import datetime
import sqlite3
from decimal import Decimal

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


def backdate_runs(db, dataset_id, days_list):
    """Move runs to now - days, oldest first in run order."""
    now = datetime.datetime.now(datetime.timezone.utc)
    with sqlite3.connect(db) as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM runs WHERE dataset_id = ?"
                " ORDER BY id",
                (dataset_id,),
            )
        ]
        assert len(ids) == len(days_list)
        for run_id, days in zip(ids, days_list):
            stamp = (
                now - datetime.timedelta(days=days)
            ).isoformat()
            conn.execute(
                "UPDATE runs SET created_at = ? WHERE id = ?",
                (stamp, run_id),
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


def scheduled_only_legacy(db, interval_days=None):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, "observed_count", "ceiling")
    store.upsert_schedule(db, dataset_id, 1440, True)
    if interval_days is not None:
        settings = store.get_dataset_settings(db, dataset_id)
        settings["expected_interval_days"] = interval_days
        store.upsert_dataset_settings(db, dataset_id, settings)
    return dataset_id, ack_id


# --- Cadence matrix ---


def test_window_math():
    assert store.ack_window_days(None, 14, 120) == 14
    assert store.ack_window_days(1, 14, 120) == 14
    assert store.ack_window_days(7, 14, 120) == 17
    assert store.ack_window_days(30, 14, 120) == 63
    assert store.ack_window_days(30, 30, 180) == 63
    assert store.ack_window_days(90, 14, 120) == 120
    assert store.ack_window_days(90, 30, 180) == 180
    assert store.ack_window_days(5.5, 14, 120) == 14


def test_monthly_history_scales_provisional_window(db, client):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    for _ in range(3):
        run_file(db, dataset_id, partner_csv(1))
    backdate_runs(db, dataset_id, [90, 60, 30])
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, "observed_count", "ceiling")
    run_file(db, dataset_id, partner_csv(50))
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["provisional"] is True
    until = datetime.datetime.fromisoformat(
        ack["backfill_provisional_until"]
    )
    days = (
        until - datetime.datetime.now(datetime.timezone.utc)
    ).days
    # Median gap 30 days (last gap 30 to today): 2*30+3 = 63.
    assert 60 <= days <= 63
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "Review windows for this dataset" in page
    assert "median delivery interval" in page


def test_expected_interval_setting_fallback(db, client):
    dataset_id, ack_id = scheduled_only_legacy(
        db, interval_days=30
    )
    windows = store.ack_cadence_windows(db, dataset_id)
    assert windows["basis"] == "setting"
    assert windows["provisional_days"] == 63
    assert windows["review_days"] == 63
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    deadline = datetime.datetime.fromisoformat(
        ack["review_deadline_at"]
    )
    days = (
        deadline
        - datetime.datetime.now(datetime.timezone.utc)
    ).days
    assert 60 <= days <= 63
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "stated expected interval of 30 days" in page


def test_expected_interval_setting_validation(db, client):
    dataset_id, _ack_id = scheduled_only_legacy(db)
    response = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"expected_interval_days": "9999"},
    )
    assert response.status_code == 400
    response = client.post(
        f"/datasets/{dataset_id}/recurring-settings",
        data={"expected_interval_days": "30"},
    )
    assert response.status_code == 302
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["expected_interval_days"] == 30


# --- Snooze ---


def test_snooze_once_with_reason(db, client):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    before = ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ]
    assert before is not None
    response = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/review-snooze",
        data={"reason": "client on leave until next quarter"},
    )
    assert response.status_code == 302
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_snoozed_at"] is not None
    assert ack["review_snooze_reason"] == (
        "client on leave until next quarter"
    )
    extended = (
        datetime.datetime.fromisoformat(
            ack["review_deadline_at"]
        )
        - datetime.datetime.fromisoformat(before)
    ).days
    assert extended == 30
    assert (
        "warning_acknowledgement_review_snoozed"
        in audit_events(db)
    )
    # Second snooze is a plain error.
    ok, error = store.snooze_ack_review_deadline(
        db, ack_id, dataset_id, owner_id(db), "again"
    )
    assert not ok and "already snoozed" in error
    # Reason required.
    dataset2, ack2 = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    ok, error = store.snooze_ack_review_deadline(
        db, ack2, dataset2, owner_id(db), "  "
    )
    assert not ok and "reason" in error


def test_snooze_resumes_paused(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    past = (
        datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(days=1)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ? WHERE id = ?",
            (past, ack_id),
        )
    monitor.evaluate_acknowledgement_alerts(db)
    assert ack_row(db, dataset_id, ack_id)["review_paused"]
    ok, new_deadline = store.snooze_ack_review_deadline(
        db, ack_id, dataset_id, owner_id(db), "back soon"
    )
    assert ok
    assert not ack_row(db, dataset_id, ack_id)["review_paused"]
    days = (
        datetime.datetime.fromisoformat(new_deadline)
        - datetime.datetime.now(datetime.timezone.utc)
    ).days
    assert 28 <= days <= 30


# --- Archive ---


def test_archive_lifecycle(db, client):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    deadline_before = ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ]
    assert deadline_before is not None
    response = client.post(f"/datasets/{dataset_id}/archive")
    assert response.status_code == 302
    dataset = store.get_dataset(db, dataset_id)
    assert dataset["archived_at"] is not None
    # Deadline frozen, not cleared: remaining time preserved.
    assert ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ] == deadline_before
    due = store.list_due_schedules(
        db,
        (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(days=365)
        ).isoformat(),
    )
    assert all(s["dataset_id"] != dataset_id for s in due)
    monitor.evaluate_acknowledgement_alerts(db)
    assert ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ] == deadline_before
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "Archived dataset" in page
    assert "Unarchive dataset" in page
    dashboard = client.get("/?status=archived").get_data(
        as_text=True
    )
    assert "orders" in dashboard
    assert "dataset_archived" in audit_events(db)
    # Double archive is a plain error; unarchive resumes.
    ok, error = store.set_dataset_archived(
        db, dataset_id, owner_id(db), True
    )
    assert not ok and "already archived" in error
    response = client.post(f"/datasets/{dataset_id}/unarchive")
    assert response.status_code == 302
    assert store.get_dataset(db, dataset_id)[
        "archived_at"
    ] is None
    # Shifted by the archived duration, not freshly minted.
    shifted = ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ]
    assert shifted >= deadline_before
    days = (
        datetime.datetime.fromisoformat(shifted)
        - datetime.datetime.now(datetime.timezone.utc)
    ).days
    assert 28 <= days <= 30
    assert "dataset_unarchived" in audit_events(db)


def test_archive_freezes_provisional(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id, "observed_count", "ceiling")
    run_file(db, dataset_id, partner_csv(50))
    past = (
        datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(days=1)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET backfill_provisional_until = ? WHERE id = ?",
            (past, ack_id),
        )
    store.set_dataset_archived(
        db, dataset_id, owner_id(db), True
    )
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["backfill_provisional_until"] == past
    assert ack["backfill_confirmed_at"] is None
    store.set_dataset_archived(
        db, dataset_id, owner_id(db), False
    )
    # Shifted by the archived duration: still past here
    # because archiving was momentary, so the next tick
    # confirms. A long archive shifts it into the future.
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["backfill_provisional_until"] is None
    assert ack["backfill_confirmed_at"] is not None


# --- Deadline clears ---


def test_deadline_clears_when_path_opens(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    assert ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ] is not None
    # Setting a source URL ends scheduled-only.
    settings = store.get_dataset_settings(db, dataset_id)
    settings["source_url"] = "https://example.com/export.csv"
    store.upsert_dataset_settings(db, dataset_id, settings)
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_deadline_at"] is None
    cleared = alerts(db, "ack_review_deadline_cleared")
    assert len(cleared) == 1
    assert "no longer" in cleared[0]["message"]
    assert (
        "warning_acknowledgement_review_deadline_cleared"
        in audit_events(db)
    )
    # Repeat ticks do not re-alert.
    monitor.evaluate_acknowledgement_alerts(db)
    assert len(alerts(db, "ack_review_deadline_cleared")) == 1


# --- Refill and multi-reason ---


def test_refill_after_deviation_demotion():
    # Two numeric acks: big deviation demoted by the aggregate
    # deviation cap frees count-cap credit for the next
    # aggregate-excess warning.
    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        {"id": 2, "column_name": "channel",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1},
    ]
    matcher = store.warning_acknowledgement_matcher(
        acks, aggregate_cap=2,
        aggregate_deviation_cap=Decimal("10"),
    )
    # Credit: amount (deviation 50), then two channel warnings;
    # count cap 2 credits amount + first channel, second
    # channel is aggregate excess. Deviation cap demotes
    # amount (50 > 10), freeing one count slot for the second
    # channel warning.
    assert matcher("amount", "sum_equals", None,
                   deviation="50", row=None)
    assert matcher("channel", "allowed", "partner", row=1)
    assert not matcher("channel", "allowed", "partner", row=2)
    demoted, promoted = matcher.finalize()
    assert len(demoted) == 1
    assert len(promoted) == 1
    assert matcher.excess == 1
    assert matcher.aggregate_excess == 0
    assert matcher.aggregate_deviation_excess == 1
    assert matcher.ack_info[2]["excess_reasons"] == {}
    assert matcher.ack_info[2]["guard_reasons"] == {}


def test_refill_skips_deviation_breakers():
    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        {"id": 2, "column_name": "tax",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "40"},
    ]
    matcher = store.warning_acknowledgement_matcher(
        acks, aggregate_cap=1,
        aggregate_deviation_cap=Decimal("10"),
    )
    assert matcher("amount", "sum_equals", None,
                   deviation="50", row=None)
    assert not matcher("tax", "sum_equals", None,
                       deviation="40", row=None)
    demoted, promoted = matcher.finalize()
    # Amount demoted by deviation; tax would break the
    # deviation cap too, so no refill and both guards show.
    assert len(demoted) == 1
    assert promoted == []
    assert matcher.ack_info[2]["excess_reasons"] == {
        "aggregate_deviation_cap": 1
    }
    assert matcher.ack_info[2]["guard_reasons"] == {
        "aggregate_cap": 1,
        "aggregate_deviation_cap": 1,
    }


def test_multi_reason_disclosure(db, client):
    dataset_id = make_dataset(db, TWO_SUM_CONTRACT, "ledger")
    run_file(db, dataset_id, "amount,tax\n50,50\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount",
        rule="sum_equals",
    )
    # Tighten both guards so one warning breaks ceiling and
    # deviation at once.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET ceiling = 0, deviation_bound = '1'"
            " WHERE id = ?",
            (ack_id,),
        )
    run_id, result = run_file(
        db, dataset_id, "amount,tax\n50,100\n"
    )
    assert result["acknowledgement_excess_warnings"] == 1
    detail = result["acknowledgement_excess_detail"]
    assert detail[0]["reasons"] == {"ceiling": 1}
    assert detail[0]["guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    page = client.get(f"/runs/{run_id}").get_data(
        as_text=True
    )
    assert "counting every guard that fired" in page
    assert "past the deviation bound" in page


def test_long_archive_shifts_clocks(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    before = ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ]
    store.set_dataset_archived(
        db, dataset_id, owner_id(db), True
    )
    long_ago = (
        datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(days=200)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE datasets SET archived_at = ? WHERE id = ?",
            (long_ago, dataset_id),
        )
    store.set_dataset_archived(
        db, dataset_id, owner_id(db), False
    )
    after = ack_row(db, dataset_id, ack_id)[
        "review_deadline_at"
    ]
    shift = (
        datetime.datetime.fromisoformat(after)
        - datetime.datetime.fromisoformat(before)
    ).days
    assert 199 <= shift <= 200


def test_paused_deadline_not_cleared_by_config(db):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    past = (
        datetime.datetime.now(datetime.timezone.utc)
        - datetime.timedelta(days=1)
    ).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET review_deadline_at = ? WHERE id = ?",
            (past, ack_id),
        )
    settings = store.get_dataset_settings(db, dataset_id)
    settings["source_url"] = "https://example.com/export.csv"
    store.upsert_dataset_settings(db, dataset_id, settings)
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_deadline_at"] == past
    assert ack["review_paused"]
    assert alerts(db, "ack_review_deadline_cleared") == []


def test_same_day_burst_does_not_collapse_cadence(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT)
    for _ in range(5):
        run_file(db, dataset_id, partner_csv(1))
    run_file(db, dataset_id, partner_csv(2))
    backdate_runs(db, dataset_id, [60, 60, 60, 60, 60, 30])
    interval, basis = store.dataset_delivery_interval_days(
        db, dataset_id
    )
    assert basis == "history"
    assert interval == 30
