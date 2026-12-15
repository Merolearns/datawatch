"""Track AB: acknowledgement growth guard and expiry alerts.

An acknowledgement covers the volume it was made for: the greater
of twice the observed count or the observed count plus ten, per
delivery. Warnings past the ceiling count as unacknowledged for
that run, disclosed on run, share, and digest surfaces, and the
owner can raise the ceiling. Expiry, expired, and contract-change
reactivation alert once each through the existing alert channels.
Consumption and expiry are audit-logged, and a no-op contract
save creates no version and reactivates nothing.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import digest
import monitor
import netguard
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {
            "name": "channel",
            "type": "string",
            "allowed": ["web", "store"],
            "severity_rules": {"allowed": "warning"},
        },
        {"name": "amount", "type": "number", "required": True, "min": 0},
    ],
}


def partner_csv(count):
    rows = ["order_id,channel,amount"]
    rows += [f"{i},partner,10" for i in range(1, count + 1)]
    return "\n".join(rows) + "\n"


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
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    c = app.test_client()
    c.post("/register", data={"username": "owner", "password": "password123", "accept_beta": "1", "accept_limits": "1"})
    return c


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(url, payload, timeout=5, **kwargs):
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(netguard, "post_https_json", fake_post)
    return sent


def owner_id(db):
    return store.get_user(db, "owner")["id"]


def make_dataset(db, contract=None):
    return store.create_dataset(
        db, owner_id(db), "orders", contract or CONTRACT
    )


def run_file(db, dataset_id, text, source="manual"):
    return monitor.execute_run(
        db, store.get_dataset(db, dataset_id), text, "orders.csv",
        source=source,
    )


def acknowledge(db, dataset_id, **kwargs):
    kwargs.setdefault("column_name", "channel")
    kwargs.setdefault("rule", "allowed")
    kwargs.setdefault("value", "partner")
    ack_id, error = store.create_warning_acknowledgement(
        db, dataset_id, owner_id(db), **kwargs
    )
    assert error is None
    return ack_id


def ack_row(db, dataset_id):
    rows = store.list_warning_acknowledgements(
        db, dataset_id, owner_id(db)
    )
    assert rows
    return rows[0]


# --- Growth guard ---


def test_ceiling_formula_and_recorded_volume(db, client):
    assert store.ack_ceiling_for(1) == 11
    assert store.ack_ceiling_for(9) == 19
    assert store.ack_ceiling_for(10) == 20
    assert store.ack_ceiling_for(20) == 40
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    ack = ack_row(db, dataset_id)
    assert ack["observed_count"] == 1
    assert ack["ceiling"] == 11


def test_growth_at_ceiling_stays_acknowledged(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    _run_id, result = run_file(db, dataset_id, partner_csv(11))
    assert result["summary"]["warnings"] == 0
    assert result["acknowledged_warnings"] == 11
    assert result["acknowledgement_excess_warnings"] == 0
    assert result["score"] == 100.0


def test_growth_one_over_ceiling_counts_as_warning(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    run_id, result = run_file(db, dataset_id, partner_csv(12))
    assert result["summary"]["warnings"] == 1
    assert result["acknowledged_warnings"] == 11
    assert result["acknowledgement_excess_warnings"] == 1
    assert result["passed"] is True
    assert result["passed_with_warnings"] is True
    # The excess warning weighs a quarter; acknowledged checks
    # leave the denominator.
    expected = round(
        100 * (1 - 0.25 / (result["checks_run"] - 11)), 1
    )
    assert result["score"] == expected
    stored = store.get_run(db, run_id)
    assert stored["warnings"] == 1
    assert stored["acknowledged_warnings"] == 11
    assert stored["acknowledgement_excess_warnings"] == 1
    # The acknowledgement itself stays active for its volume.
    assert ack_row(db, dataset_id)["active"] is True
    _run_id, result = run_file(db, dataset_id, partner_csv(3))
    assert result["summary"]["warnings"] == 0
    assert result["acknowledged_warnings"] == 3


def test_growth_large_observed_uses_double(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(20))
    acknowledge(db, dataset_id)
    assert ack_row(db, dataset_id)["ceiling"] == 40
    _run_id, result = run_file(db, dataset_id, partner_csv(41))
    assert result["acknowledged_warnings"] == 40
    assert result["acknowledgement_excess_warnings"] == 1
    assert result["summary"]["warnings"] == 1


def test_legacy_acknowledgement_without_ceiling_is_unlimited(
    db, client
):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(db, dataset_id)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE warning_acknowledgements"
            " SET observed_count = NULL, ceiling = NULL WHERE id = ?",
            (ack_id,),
        )
    _run_id, result = run_file(db, dataset_id, partner_csv(50))
    assert result["acknowledged_warnings"] == 50
    assert result["acknowledgement_excess_warnings"] == 0
    assert result["summary"]["warnings"] == 0


def test_excess_disclosed_on_run_share_and_digest(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    run_id, _result = run_file(db, dataset_id, partner_csv(15))
    page = client.get(f"/runs/{run_id}")
    assert page.status_code == 200
    assert b"Acknowledgement ceiling exceeded" in page.data
    assert b"covers 11" in page.data
    assert b"4 warnings" in page.data
    store.create_share_link(
        db, run_id, "growth-share-token",
        (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    )
    share = client.get("/share/growth-share-token")
    assert share.status_code == 200
    assert b"need review" in share.data
    result = digest.weekly_digest(db, owner_id(db))
    assert result["totals"]["acknowledgement_excess_warnings"] == 4
    # Warnings total: the pre-acknowledgement run plus the excess.
    assert result["totals"]["warnings"] == 5
    assert result["totals"]["acknowledged_warnings"] == 11
    row = result["datasets"][0]
    assert row["acknowledgement_excess_total"] == 4
    page = client.get("/digest")
    assert b"past acknowledgement limits" in page.data
    assert b"grew past what an acknowledgement covers" in page.data


def test_raise_ceiling_route_audit_and_guard(db, client, app):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(db, dataset_id)
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/ceiling",
        data={"ceiling": "30"},
    )
    assert resp.status_code == 302
    assert ack_row(db, dataset_id)["ceiling"] == 30
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_ceiling_raised"
    )
    assert len(audit) == 1
    assert audit[0]["metadata"]["previous_ceiling"] == 11
    assert audit[0]["metadata"]["ceiling"] == 30
    _run_id, result = run_file(db, dataset_id, partner_csv(25))
    assert result["acknowledged_warnings"] == 25
    assert result["acknowledgement_excess_warnings"] == 0


def test_raise_ceiling_rejects_invalid_and_non_owner(db, client, app):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(db, dataset_id)
    url = (
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/ceiling"
    )
    for bad in ("11", "5", "0", "-3", "abc", "1000001", ""):
        resp = client.post(url, data={"ceiling": bad})
        assert resp.status_code == 400, bad
    assert ack_row(db, dataset_id)["ceiling"] == 11
    other = app.test_client()
    other.post(
        "/register",
        data={"username": "intruder", "password": "password123", "accept_beta": "1", "accept_limits": "1"},
    )
    resp = other.post(url, data={"ceiling": "50"})
    assert resp.status_code == 404
    assert ack_row(db, dataset_id)["ceiling"] == 11


# --- Expiry and reactivation alerts ---


def ack_with_webhook(db, dataset_id, **kwargs):
    store.upsert_dataset_settings(
        db, dataset_id,
        {"webhook_url": "https://hooks.example.com/services/x"},
    )
    return acknowledge(db, dataset_id, **kwargs)


def test_expiring_alert_once_with_delivery_log(db, client, posts):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_with_webhook(
        db, dataset_id, scope="days_30", note="secret-note-text",
        now=datetime.now(timezone.utc) - timedelta(days=28),
    )
    created = monitor.evaluate_acknowledgement_alerts(db)
    assert len(created) == 1
    assert created[0]["rule"] == "ack_expiring"
    assert "partner" not in created[0]["message"]
    assert "secret-note-text" not in created[0]["message"]
    assert len(posts) == 1
    assert "secret-note-text" not in str(posts[0][1])
    deliveries = store.list_webhook_deliveries(db, dataset_id)
    assert len(deliveries) == 1
    assert deliveries[0]["alert_id"] == created[0]["id"]
    # Repeat ticks never re-alert.
    assert monitor.evaluate_acknowledgement_alerts(db) == []
    assert len(posts) == 1


def test_expired_alert_and_audit_once(db, client, posts):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_with_webhook(
        db, dataset_id, scope="days_30",
        now=datetime.now(timezone.utc) - timedelta(days=31),
    )
    created = monitor.evaluate_acknowledgement_alerts(db)
    assert [a["rule"] for a in created] == ["ack_expired"]
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_expired"
    )
    assert len(audit) == 1
    assert "partner" not in str(audit[0]["metadata"])
    assert monitor.evaluate_acknowledgement_alerts(db) == []


def test_ancient_expiry_audits_without_alert(db, client, posts):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_with_webhook(
        db, dataset_id, scope="days_30",
        now=datetime.now(timezone.utc) - timedelta(days=90),
    )
    assert monitor.evaluate_acknowledgement_alerts(db) == []
    assert posts == []
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_expired"
    )
    assert len(audit) == 1
    assert monitor.evaluate_acknowledgement_alerts(db) == []
    assert len(store.list_audit_log(
        db, event_type="warning_acknowledgement_expired"
    )) == 1


def test_contract_change_reactivation_alert_and_audit(
    db, client, posts
):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_with_webhook(db, dataset_id)
    changed = {
        "name": "orders",
        "columns": [
            *CONTRACT["columns"],
            {"name": "currency", "type": "string"},
        ],
    }
    store.update_dataset_contract(
        db, dataset_id, owner_id(db), "orders", changed
    )
    created = monitor.evaluate_acknowledgement_alerts(db)
    assert [a["rule"] for a in created] == ["ack_reactivated"]
    assert len(posts) == 1
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_reactivated"
    )
    assert len(audit) == 1
    assert monitor.evaluate_acknowledgement_alerts(db) == []


def test_digest_lists_upcoming_expiries(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(
        db, dataset_id, scope="days_30",
        now=datetime.now(timezone.utc) - timedelta(days=25),
    )
    result = digest.weekly_digest(db, owner_id(db))
    assert result["totals"]["upcoming_ack_expiries"] == 1
    assert result["datasets"][0]["upcoming_ack_expiries"] == 1
    page = client.get("/digest")
    assert b"expiring in the next" in page.data
    assert b"expiring soon" in page.data


def test_all_values_observed_uses_exact_summary_when_truncated(
    db, client
):
    import json as json_module

    dataset_id = make_dataset(db)
    run_id, _result = run_file(db, dataset_id, partner_csv(3))
    # Simulate a truncated retained list: the exact group summary
    # says 9,000 matching warnings, retained rows say 3.
    with sqlite3.connect(db) as conn:
        metadata = json_module.loads(conn.execute(
            "SELECT violation_metadata_json FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()[0])
        for group in metadata["violations_summary"]:
            if group["rule"] == "allowed":
                group["count"] = 9000
        conn.execute(
            "UPDATE runs SET violation_metadata_json = ? WHERE id = ?",
            (json_module.dumps(metadata), run_id),
        )
    acknowledge(db, dataset_id, value=None)
    ack = ack_row(db, dataset_id)
    assert ack["observed_count"] == 9000
    assert ack["ceiling"] == 18000


def test_renew_extends_and_rearms_expiry_alert(db, client, posts):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = ack_with_webhook(
        db, dataset_id, scope="days_30",
        now=datetime.now(timezone.utc) - timedelta(days=28),
    )
    assert len(monitor.evaluate_acknowledgement_alerts(db)) == 1
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/renew"
    )
    assert resp.status_code == 302
    ack = ack_row(db, dataset_id)
    assert ack["active"] is True
    expires = datetime.fromisoformat(ack["expires_at"])
    assert expires > datetime.now(timezone.utc) + timedelta(days=29)
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_renewed"
    )
    assert len(audit) == 1
    # No immediate re-alert; the new expiry warns when it nears.
    assert monitor.evaluate_acknowledgement_alerts(db) == []
    near = datetime.now(timezone.utc) + timedelta(days=28)
    created = monitor.evaluate_acknowledgement_alerts(db, now=near)
    assert [a["rule"] for a in created] == ["ack_expiring"]


def test_renew_rejects_other_scopes(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(db, dataset_id)
    resp = client.post(
        f"/datasets/{dataset_id}/warning-acknowledgements"
        f"/{ack_id}/renew"
    )
    assert resp.status_code == 400


def test_consumption_is_audited(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    ack_id = acknowledge(db, dataset_id, scope="next_delivery")
    run_id, _result = run_file(db, dataset_id, partner_csv(1))
    audit = store.list_audit_log(
        db, event_type="warning_acknowledgement_consumed"
    )
    assert len(audit) == 1
    assert audit[0]["metadata"]["acknowledgement_id"] == ack_id
    assert audit[0]["metadata"]["run_id"] == run_id
    assert "partner" not in str(audit[0]["metadata"])


# --- No-op contract save ---


def test_noop_save_creates_no_version_and_keeps_ack(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    result = store.update_dataset_contract(
        db, dataset_id, owner_id(db), "orders", CONTRACT,
        return_changed=True,
    )
    assert result == (1, False)
    versions = store.list_contract_versions(
        db, dataset_id, owner_id(db)
    )
    assert len(versions) == 1
    _run_id, run = run_file(db, dataset_id, partner_csv(1))
    assert run["acknowledged_warnings"] == 1
    assert run["summary"]["warnings"] == 0


def test_changed_save_versions_and_reactivates(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    changed = {
        "name": "orders",
        "columns": [
            *CONTRACT["columns"],
            {"name": "currency", "type": "string"},
        ],
    }
    result = store.update_dataset_contract(
        db, dataset_id, owner_id(db), "orders", changed,
        return_changed=True,
    )
    assert result == (2, True)
    _run_id, run = run_file(
        db, dataset_id,
        "order_id,channel,amount,currency\n1,partner,10,USD\n",
    )
    assert run["acknowledged_warnings"] == 0
    assert run["summary"]["warnings"] == 1


def test_rename_only_save_creates_no_version(db, client):
    dataset_id = make_dataset(db)
    result = store.update_dataset_contract(
        db, dataset_id, owner_id(db), "renamed", CONTRACT,
        return_changed=True,
    )
    assert result == (1, False)
    assert store.get_dataset(db, dataset_id)["name"] == "renamed"
    assert len(store.list_contract_versions(
        db, dataset_id, owner_id(db)
    )) == 1


def test_builder_edit_warns_about_reactivation(db, client):
    dataset_id = make_dataset(db)
    run_file(db, dataset_id, partner_csv(1))
    acknowledge(db, dataset_id)
    page = client.get(f"/datasets/{dataset_id}/edit")
    assert page.status_code == 200
    assert b"will reactivate 1 active warning acknowledgement" in (
        page.data
    )


def test_builder_unchanged_save_says_nothing_changed(db, client):
    form = {
        "dataset_name": "orders",
        "col_name": ["order_id", "channel"],
        "col_type": ["integer", "string"],
        "col_required": ["yes", "no"],
        "col_unique": ["yes", "no"],
        "col_min": ["", ""],
        "col_max": ["", ""],
        "col_pattern": ["", ""],
        "col_allowed": ["", "web, store"],
        "col_aliases": ["", ""],
        "col_date_format": ["", ""],
        "col_severity": ["error", "warning"],
    }
    resp = client.post("/datasets/new", data=form)
    assert resp.status_code == 302
    dataset_id = store.list_datasets(db, owner_id(db))[0]["id"]
    resp = client.post(f"/datasets/{dataset_id}/edit", data=form)
    assert resp.status_code == 302
    assert "notice=unchanged" in resp.headers["Location"]
    assert len(store.list_contract_versions(
        db, dataset_id, owner_id(db)
    )) == 1
    page = client.get(resp.headers["Location"])
    assert b"Nothing changed" in page.data
    assert b"does not reactivate" in page.data
