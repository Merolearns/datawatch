"""Track AO: guard disclosure everywhere.

Every guard that fired on excess warnings rides alert
messages, webhook payloads, email alerts, the digest, share
pages, and the ingest and runs APIs, beside the precedence
counts, with non-additive wording where they differ. Alerts
and share pages carry counts only, never acknowledged
values or group names. Refill priority rotates to the least
recently refill-credited acknowledgement. Provisional and
review-deadline dates keep a cadence basis snapshot shown
beside the operative date.
"""

import re
import sqlite3
from decimal import Decimal

import pytest

import digest
import engine
import mailer
import monitor
import store
from app import create_app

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

GROUP_CONTRACT = {
    "name": "sales",
    "columns": [
        {"name": "location", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ],
    "cross_rules": [
        {
            "kind": "group_sum_equals",
            "column": "amount",
            "group_by": "location",
            "expected": 100,
            "severity": "warning",
        },
    ],
}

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


def make_dataset(db, contract, name="ledger"):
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


def multi_guard_run(db):
    """One excess warning past ceiling and deviation at once."""
    dataset_id = make_dataset(db, TWO_SUM_CONTRACT)
    run_file(db, dataset_id, "amount,tax\n50,50\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="amount", rule="sum_equals",
    )
    tighten(db, ack_id, ceiling=0, deviation_bound="1")
    store.set_alert_rules(db, dataset_id, None, None, 0)
    run_id, result = run_file(
        db, dataset_id, "amount,tax\n50,100\n"
    )
    assert result["acknowledgement_excess_reasons"] == {
        "ceiling": 1
    }
    assert result["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    return dataset_id, ack_id, run_id, result


# --- Guard totals unit ---


def test_guard_totals_and_disclosure():
    detail = [
        {"reasons": {"ceiling": 2},
         "guard_reasons": {"ceiling": 2, "deviation": 1}},
        {"reasons": {"aggregate_cap": 1},
         "guard_reasons": {
             "aggregate_cap": 1,
             "aggregate_deviation_cap": 1,
         }},
    ]
    precedence, guards = engine.guard_reason_totals(detail)
    assert precedence == {"ceiling": 2, "aggregate_cap": 1}
    assert guards == {
        "ceiling": 2, "deviation": 1, "aggregate_cap": 1,
        "aggregate_deviation_cap": 1,
    }
    sentence = engine.guard_disclosure(detail)
    assert "do not add up" in sentence
    assert "3 excess warnings are counted once each" in sentence
    assert "2 past the ceiling" in sentence
    assert "1 past the dataset aggregate deviation cap" in sentence
    # Nothing hidden: no sentence, precedence already told it.
    plain = [{"reasons": {"ceiling": 1},
              "guard_reasons": {"ceiling": 1}}]
    assert engine.guard_disclosure(plain) is None
    assert engine.guard_disclosure([]) is None
    assert engine.guard_disclosure(None) is None


# --- Alerts, webhook, email ---


def test_alert_webhook_email_guard_disclosure(db, monkeypatch):
    dataset_id, _ack_id, run_id, _result = multi_guard_run(db)
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        alerts = [
            dict(row) for row in conn.execute(
                "SELECT * FROM alerts WHERE rule = 'warnings_above'"
            )
        ]
    assert len(alerts) == 1
    message = alerts[0]["message"]
    assert "counting every acknowledgement guard" in message.lower()
    assert "do not add up" in message
    assert "1 past the deviation bound" in message

    dataset = store.get_dataset(db, dataset_id)
    run = store.get_run(db, run_id)
    payload = monitor.webhook_payload(dataset, alerts[0], run)
    assert payload["run"]["acknowledgement_excess_reasons"] == {
        "ceiling": 1
    }
    assert payload["run"]["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    assert "do not add up" in payload["text"]

    sent = []
    monkeypatch.setattr(mailer, "is_enabled", lambda: True)
    monkeypatch.setattr(
        mailer, "dispatch",
        lambda to, subject, text, kind=None: sent.append(text)
        or True,
    )
    monkeypatch.setattr(
        store, "get_alert_email_target",
        lambda db_path, dataset_id: "owner@example.com",
    )
    alert_id = store.create_alert(
        db, dataset_id, run_id, "warnings_above", message
    )
    alert = {"id": alert_id, "message": message}
    assert monitor.dispatch_email_alert(
        db, dataset, alert, run
    )
    assert len(sent) == 1
    assert "do not add up" in sent[0]
    assert "1 past the deviation bound" in sent[0]


def test_alert_never_carries_group_name(db):
    dataset_id = make_dataset(db, GROUP_CONTRACT, "sales")
    run_file(db, dataset_id, "location,amount\nsecret-group,50\n")
    ack_id = acknowledge(
        db, dataset_id, column_name="location",
        rule="group_sum_equals", group="secret-group",
    )
    tighten(db, ack_id, ceiling=0, deviation_bound="1")
    store.set_alert_rules(db, dataset_id, None, None, 0)
    run_id, result = run_file(
        db, dataset_id, "location,amount\nsecret-group,50\n"
    )
    assert result["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    with sqlite3.connect(db) as conn:
        messages = [
            row[0] for row in conn.execute(
                "SELECT message FROM alerts"
            )
        ]
    assert messages
    for message in messages:
        assert "secret-group" not in message
    dataset = store.get_dataset(db, dataset_id)
    run = store.get_run(db, run_id)
    payload = monitor.webhook_payload(
        dataset, {"id": 1, "rule": "warnings_above",
                  "message": messages[0]}, run,
    )
    assert "secret-group" not in str(payload)


# --- Share, digest, API ---


def test_share_digest_and_runs_api_guard_disclosure(db, client):
    dataset_id, _ack_id, run_id, _result = multi_guard_run(db)

    resp = client.post(
        f"/runs/{run_id}/share", data={"expires_days": "7"}
    )
    assert resp.status_code == 200
    url = re.search(
        r'value="(https?://[^"/]+/share/[^"]+)"',
        resp.get_data(as_text=True),
    ).group(1)
    share = client.get(
        "/share/" + url.rsplit("/", 1)[1]
    ).get_data(as_text=True)
    assert "do not add up" in share
    assert "1 past the deviation bound" in share

    weekly = digest.weekly_digest(db, owner_id(db))
    assert weekly["totals"]["acknowledgement_excess_reasons"] == {
        "ceiling": 1
    }
    assert weekly["totals"]["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    page = client.get("/digest").get_data(as_text=True)
    assert "do not add up" in page
    assert "past the deviation bound" in page

    runs = client.get(
        f"/api/datasets/{dataset_id}/runs"
    ).get_json()
    assert runs[0]["acknowledgement_excess_reasons"] == {
        "ceiling": 1
    }
    assert runs[0]["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }


def test_ingest_api_guard_disclosure(db, client):
    dataset_id, _ack_id, _run_id, _result = multi_guard_run(db)
    page = client.post(
        "/account/api-keys", data={"name": "ci"}
    ).get_data(as_text=True)
    key = re.search(r'value="(dw_live_[^"]+)"', page).group(1)
    resp = client.post(
        f"/api/datasets/{dataset_id}/ingest",
        data="amount,tax\n50,100\n",
        headers={"X-API-Key": key},
    )
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["acknowledgement_excess_reasons"] == {
        "ceiling": 1
    }
    assert body["acknowledgement_guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }


# --- Refill fairness ---


def refill_matcher(stamps):
    # stamps: ack id -> (created_at, last_refill_at)
    def stamp(ack_id):
        created, credited = stamps.get(
            ack_id, ("2026-01-01T00:00:00+00:00", None)
        )
        return {"created_at": created,
                "last_refill_at": credited}

    acks = [
        {"id": 1, "column_name": "amount",
         "rule": "sum_equals", "value": None,
         "ceiling": 10, "observed_count": 1,
         "deviation_bound": "100",
         "observed_deviation": "50"},
        {"id": 2, "column_name": "channel",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1, **stamp(2)},
        {"id": 3, "column_name": "sku",
         "rule": "allowed", "value": "partner",
         "ceiling": 10, "observed_count": 1, **stamp(3)},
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


def test_refill_no_history_keeps_id_order():
    matcher = refill_matcher({})
    demoted, promoted = matcher.finalize()
    # Amount demoted by deviation; one refill slot, oldest
    # acknowledgement first when nobody has credit history.
    assert len(demoted) == 1
    assert promoted == [("channel", "allowed", None, None, 3)]
    assert matcher.refill_credited == [2]


def test_refill_rotates_to_least_recently_credited():
    # Ack 2 credited recently, ack 3 created long ago and
    # never credited: ack 3 wins.
    matcher = refill_matcher({
        2: ("2026-01-01T00:00:00+00:00",
            "2026-06-01T00:00:00+00:00"),
        3: ("2026-01-02T00:00:00+00:00", None),
    })
    _demoted, promoted = matcher.finalize()
    assert promoted == [("sku", "allowed", None, None, 4)]
    assert matcher.refill_credited == [3]
    # Both credited: the older credit wins.
    matcher = refill_matcher({
        2: ("2026-01-01T00:00:00+00:00",
            "2026-02-01T00:00:00+00:00"),
        3: ("2026-01-01T00:00:00+00:00",
            "2026-03-01T00:00:00+00:00"),
    })
    _demoted, promoted = matcher.finalize()
    assert promoted == [("channel", "allowed", None, None, 3)]
    assert matcher.refill_credited == [2]
    # A brand-new acknowledgement cannot jump ahead of one
    # credited long ago: it queues by creation time.
    matcher = refill_matcher({
        2: ("2026-01-01T00:00:00+00:00",
            "2026-02-01T00:00:00+00:00"),
        3: ("2026-06-01T00:00:00+00:00", None),
    })
    _demoted, promoted = matcher.finalize()
    assert promoted == [("channel", "allowed", None, None, 3)]
    assert matcher.refill_credited == [2]


def test_refill_credit_stamped_on_delivery_only(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT, "orders")
    run_id, _ = run_file(
        db, dataset_id, "order_id,channel\n1,partner\n"
    )
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )

    class FakeMatcher:
        ack_info = {ack_id: {"matched": 1}}
        refill_credited = [ack_id]

    store.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=False
    )
    assert ack_row(db, dataset_id, ack_id)[
        "last_refill_at"
    ] is None
    store.record_ack_matched_counts(
        db, FakeMatcher(), run_id, delivery=True
    )
    assert ack_row(db, dataset_id, ack_id)[
        "last_refill_at"
    ] is not None


# --- Cadence basis snapshot ---


def partner_csv(count):
    rows = "\n".join(f"{i},partner" for i in range(1, count + 1))
    return f"order_id,channel\n{rows}\n"


def make_legacy(db, ack_id):
    tighten(db, ack_id, observed_count=None, ceiling=None)


def set_interval(db, dataset_id, days):
    settings = store.get_dataset_settings(db, dataset_id)
    settings["expected_interval_days"] = days
    store.upsert_dataset_settings(db, dataset_id, settings)


def test_provisional_basis_snapshot(db, client):
    dataset_id = make_dataset(db, PARTNER_CONTRACT, "orders")
    run_file(db, dataset_id, partner_csv(1))
    set_interval(db, dataset_id, 30)
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id)
    run_file(db, dataset_id, partner_csv(50))
    ack = ack_row(db, dataset_id, ack_id)
    basis = ack["provisional_basis"]
    assert basis["basis"] == "setting"
    assert basis["interval_days"] == 30
    assert basis["window_days"] == 63
    assert basis["capped"] is False
    assert basis["floored"] is False
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "that date was set with a 63 day window" in page
    assert "stated expected interval of 30 days" in page
    # Cadence moves later: the snapshot, and the date, stay.
    set_interval(db, dataset_id, 1)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["provisional_basis"]["window_days"] == 63
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "that date was set with a 63 day window" in page


def test_provisional_basis_capped_and_thin(db):
    dataset_id = make_dataset(db, PARTNER_CONTRACT, "orders")
    run_file(db, dataset_id, partner_csv(1))
    set_interval(db, dataset_id, 365)
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id)
    run_file(db, dataset_id, partner_csv(50))
    basis = ack_row(db, dataset_id, ack_id)["provisional_basis"]
    assert basis["window_days"] == 120
    assert basis["capped"] is True

    dataset_id = make_dataset(db, PARTNER_CONTRACT, "thin")
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id)
    run_file(db, dataset_id, partner_csv(50))
    basis = ack_row(db, dataset_id, ack_id)["provisional_basis"]
    assert basis["basis"] == "thin"
    assert basis["interval_days"] is None
    assert basis["window_days"] == 14
    assert basis["floored"] is True


def scheduled_only_legacy(db, interval_days=None):
    dataset_id = make_dataset(db, PARTNER_CONTRACT, "orders")
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(
        db, dataset_id, column_name="channel", rule="allowed",
        value="partner",
    )
    make_legacy(db, ack_id)
    store.upsert_schedule(db, dataset_id, 1440, True)
    if interval_days is not None:
        set_interval(db, dataset_id, interval_days)
    return dataset_id, ack_id


def test_review_basis_snapshot_snooze_and_clear(db, client):
    dataset_id, ack_id = scheduled_only_legacy(db)
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_deadline_at"] is not None
    basis = ack["review_basis"]
    assert basis["basis"] == "thin"
    assert basis["window_days"] == 30
    assert basis["floored"] is True
    page = client.get(f"/datasets/{dataset_id}").get_data(
        as_text=True
    )
    assert "that date was set with a 30 day window" in page
    assert "history was too thin" in page

    # Snooze restamps the basis behind the new date.
    set_interval(db, dataset_id, 30)
    ok, _deadline = store.snooze_ack_review_deadline(
        db, ack_id, dataset_id, owner_id(db), "client away"
    )
    assert ok
    basis = ack_row(db, dataset_id, ack_id)["review_basis"]
    assert basis["basis"] == "setting"
    assert basis["window_days"] == 63

    # Clearing the deadline clears its snapshot.
    settings = store.get_dataset_settings(db, dataset_id)
    settings["source_url"] = "https://example.com/export.csv"
    store.upsert_dataset_settings(db, dataset_id, settings)
    monitor.evaluate_acknowledgement_alerts(db)
    ack = ack_row(db, dataset_id, ack_id)
    assert ack["review_deadline_at"] is None
    assert ack["review_basis"] is None


def test_export_carries_basis_snapshot(db, client):
    dataset_id, ack_id = scheduled_only_legacy(
        db, interval_days=30
    )
    monitor.evaluate_acknowledgement_alerts(db)
    export = store.export_account(db, owner_id(db))
    acks = [
        ack
        for dataset in export["datasets"]
        for ack in dataset["warning_acknowledgements"]
        if ack["id"] == ack_id
    ]
    assert len(acks) == 1
    assert '"basis": "setting"' in acks[0]["review_basis"]
    assert "last_refill_at" in acks[0]
