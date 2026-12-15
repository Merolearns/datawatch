import sqlite3

import pytest

import auth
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


def register(client, username="tester", accept=False):
    data = {"username": username, "password": "password123"}
    if accept:
        data["accept_beta"] = "1"
        data["accept_limits"] = "1"
    else:
        # Opt out of the conftest fixture acceptance: this
        # suite exercises the gate itself.
        data["_test_no_beta_accept"] = "1"
    resp = client.post("/register", data=data,
                       follow_redirects=True)
    assert resp.status_code == 200


def test_new_account_blocked_until_acceptance(app_client):
    client, db = app_client
    register(client)
    resp = client.post("/datasets/import-contract", data={})
    assert resp.status_code == 302
    assert "/beta-accept" in resp.location
    assert store.list_datasets(
        db, store.get_user(db, "tester")["id"]) == []
    # Synthetic sample is exempt.
    assert "/beta-accept" not in (
        client.post("/datasets/sample").location or "")
    # Unchecked acceptance does not record.
    resp = client.post("/beta-accept", data={})
    assert resp.status_code == 400
    resp = client.post(
        "/beta-accept",
        data={"accept_beta": "1",
              "accept_limits": "1",
              "next": "/datasets/new"})
    assert resp.status_code == 302
    assert resp.location.endswith("/datasets/new")
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT version, accepted_at, ip_hash"
            " FROM beta_acceptances").fetchone()
    assert row[0] == pilot.BETA_TERMS_VERSION
    assert row[1]
    assert len(row[2]) == 64
    # Gate open now.
    resp = client.post("/datasets/import-contract", data={})
    assert "/beta-accept" not in (resp.location or "")


def test_acceptance_at_registration(app_client):
    client, db = app_client
    register(client, accept=True)
    state = pilot.beta_acceptance_state(
        db, store.get_user(db, "tester")["id"])
    assert state["required"] and state["accepted"]
    assert not state["blocked"]


def test_grandfathered_account_notice_not_blocked(app_client):
    client, db = app_client
    # Account created outside web registration predates gate.
    client.get("/")
    store._test_skip_beta_accept = True
    try:
        uid = store.create_user(
            db, "oldtimer", auth.hash_password("password123"))
    finally:
        store._test_skip_beta_accept = False
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET created_at = ? WHERE id = ?",
            ("2026-12-01T00:00:00+00:00", uid))
        conn.commit()
    state = pilot.beta_acceptance_state(
        db, uid, "oldtimer",
        created_at="2026-12-01T00:00:00+00:00")
    assert state["grandfathered"] and not state["blocked"]
    # Past the deadline, grandfathering ends.
    import datetime
    late = pilot.beta_acceptance_state(
        db, uid, "oldtimer",
        created_at="2026-12-01T00:00:00+00:00",
        now=datetime.datetime(
            2027, 1, 16, tzinfo=datetime.timezone.utc))
    assert late["blocked"]
    # Post-cutoff account without marker fails closed.
    fresh = pilot.beta_acceptance_state(
        db, uid, "oldtimer",
        created_at="2026-12-20T00:00:00+00:00")
    assert fresh["blocked"]
    client.post("/login", data={
        "username": "oldtimer", "password": "password123"})
    dash = client.get("/").get_data(as_text=True)
    assert "Beta terms updated" in dash
    assert "keeps working" in dash
    page = client.get("/beta-terms").get_data(as_text=True)
    assert "version 2" in page


def test_version_bump_requires_reaccept(app_client,
                                          monkeypatch):
    client, db = app_client
    register(client, accept=True)
    uid = store.get_user(db, "tester")["id"]
    monkeypatch.setattr(
        pilot, "BETA_TERMS_VERSION",
        pilot.BETA_TERMS_VERSION + 1)
    state = pilot.beta_acceptance_state(db, uid)
    assert state["blocked"]
    resp = client.post("/datasets/import-contract", data={})
    assert "/beta-accept" in resp.location


def test_pilot_data_terms_and_alert_promise(app_client):
    client, _ = app_client
    page = client.get("/pilot-data-terms")
    assert page.status_code == 200
    assert page.headers.get("X-Robots-Tag") == \
        "noindex, nofollow"
    text = page.get_data(as_text=True)
    assert "synthetic or anonymized" in text
    assert "Email alerts are not enabled yet" in text
    assert "in the app and by webhook" in text
    terms = client.get("/beta-terms").get_data(as_text=True)
    assert "Email alerts are not enabled yet" in terms
    assert "/pilot-data-terms" in terms
    docs = client.get("/api-docs").get_data(as_text=True)
    assert "Email alerts are" in docs
    assert "not enabled yet" in docs
