import sqlite3

import pytest

import pilot
import store
from app import create_app


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def register(client, username="tester", accept=True):
    data = {"username": username, "password": "password123"}
    if accept:
        data["accept_beta"] = "1"
        data["accept_limits"] = "1"
    else:
        data["_test_no_beta_accept"] = "1"
    resp = client.post("/register", data=data,
                       follow_redirects=True)
    assert resp.status_code == 200


def test_account_page_shows_receipt(app_client):
    client, db = app_client
    register(client)
    page = client.get("/account").get_data(as_text=True)
    assert "Beta terms acceptance" in page
    assert f"version {pilot.BETA_TERMS_VERSION}" in page
    assert "at sign-up" in page
    assert "Terms reference code:" in page
    assert "included in your account export" in page
    user = store.get_user(db, "tester")
    receipt = pilot.beta_acceptance_receipt(
        db, user["id"], "tester")
    assert receipt["version"] == pilot.BETA_TERMS_VERSION
    assert receipt["method"] == "registration"
    assert len(receipt["terms_hash_short"]) == 12
    assert receipt["terms_changed"] is False
    # Hashes of address and user agent never reach the page.
    with sqlite3.connect(db) as conn:
        ip_hash, ua_hash = conn.execute(
            "SELECT ip_hash, ua_hash FROM beta_acceptances"
        ).fetchone()
    assert ip_hash not in page
    assert ua_hash not in page


def test_export_includes_acceptance_disclosed_only(app_client):
    client, db = app_client
    register(client)
    user = store.get_user(db, "tester")
    export = store.export_account(db, user["id"])
    rows = export["beta_acceptances"]
    assert len(rows) == 1
    assert rows[0]["version"] == pilot.BETA_TERMS_VERSION
    assert rows[0]["method"] == "registration"
    assert rows[0]["accepted_at"]
    assert len(rows[0]["terms_hash"]) == 64
    assert "ip_hash" not in rows[0]
    assert "ua_hash" not in rows[0]
    # Username binding: a reused id with another name
    # exports nothing of the old acceptance.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET username = 'someoneelse'"
            " WHERE id = ?", (user["id"],))
        conn.commit()
    export = store.export_account(db, user["id"])
    assert export["beta_acceptances"] == []
    assert export["beta_acceptances_status"] == "none_recorded"
    assert "excluded from this export" in \
        export["beta_acceptances_note"]
    # Receipt is username-bound like the export.
    assert pilot.beta_acceptance_receipt(
        db, user["id"], "someoneelse") is None


def test_terms_changed_notice_on_bump(app_client):
    client, db = app_client
    register(client, accept=False)
    user = store.get_user(db, "tester")
    # Older acceptance on record, current version not yet.
    pilot._connect(db).close()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO beta_acceptances"
            " (user_id, username, version, accepted_at,"
            " ip_hash, terms_hash, method, ua_hash)"
            " VALUES (?, 'tester', ?,"
            " '2026-12-01T00:00:00+00:00', 'x', ?,"
            " 'registration', 'y')",
            (user["id"], pilot.BETA_TERMS_VERSION - 1,
             "a" * 64))
        conn.commit()
    state = pilot.beta_acceptance_state(
        db, user["id"], "tester")
    assert state["terms_changed"] is True
    assert state["previous_version"] == \
        pilot.BETA_TERMS_VERSION - 1
    assert state["blocked"] is True
    page = client.get("/beta-accept").get_data(as_text=True)
    assert "The beta terms changed since you" in page
    assert "material update" in page
    assert "Nothing about your existing datasets" in page
    assert "Scheduled" in page
    assert "delete the account" in page
    account = client.get("/account").get_data(as_text=True)
    assert "The beta terms have changed since then" in account


def test_no_acceptance_receipt_wording(app_client):
    client, db = app_client
    register(client, accept=False)
    page = client.get("/account").get_data(as_text=True)
    assert "No beta terms acceptance is on record" in page
    user = store.get_user(db, "tester")
    assert pilot.beta_acceptance_receipt(
        db, user["id"], "tester") is None
    export = store.export_account(db, user["id"])
    assert export["beta_acceptances"] == []
