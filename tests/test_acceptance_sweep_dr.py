"""Track DR: fixture users default to beta-accepted.

The DP acceptance gate broke every suite that registered or
seeded a user as a fixture. conftest defaults fixture users to
accepted; the gate itself stays covered by
tests/test_pilot_acceptance_dp.py through explicit opt-outs.
"""

from pathlib import Path

import pytest

import auth
import pilot
import store
from app import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def test_register_fixture_defaults_to_accepted(app_client):
    client, db = app_client
    resp = client.post(
        "/register",
        data={"username": "fixture",
              "password": "password123"})
    assert resp.status_code == 302
    assert "/beta-accept" not in resp.location
    state = pilot.beta_acceptance_state(
        db, store.get_user(db, "fixture")["id"], "fixture",
        created_at="2026-12-20T00:00:00+00:00")
    assert state["accepted"] and not state["blocked"]


def test_register_sentinel_opts_out_of_fixture(app_client):
    client, db = app_client
    resp = client.post(
        "/register",
        data={"username": "gated",
              "password": "password123",
              "_test_no_beta_accept": "1"})
    assert resp.status_code == 302
    assert "/beta-accept" in resp.location
    state = pilot.beta_acceptance_state(
        db, store.get_user(db, "gated")["id"], "gated",
        created_at="2026-12-20T00:00:00+00:00")
    assert state["blocked"] and not state["accepted"]


def test_seeded_user_defaults_to_accepted(app_client):
    client, db = app_client
    client.get("/")
    uid = store.create_user(
        db, "seeded", auth.hash_password("password123"))
    state = pilot.beta_acceptance_state(
        db, uid, "seeded",
        created_at="2026-12-20T00:00:00+00:00")
    assert state["accepted"] and not state["blocked"]
    # Harness and load seeds record acceptance explicitly:
    # they run outside pytest, without the conftest fixture.
    for script in ("scripts/rendered_proof.py",
                   "scripts/load_test.py"):
        text = (ROOT / script).read_text()
        assert "record_beta_acceptance" in text, script


def test_partial_acceptance_stays_blocked(app_client):
    # Only one of the two boxes checked: conftest must not
    # complete the pair, and the gate stays closed.
    client, db = app_client
    resp = client.post(
        "/register",
        data={"username": "partial",
              "password": "password123",
              "accept_beta": "1"})
    assert resp.status_code == 302
    assert "/beta-accept" in resp.location
    state = pilot.beta_acceptance_state(
        db, store.get_user(db, "partial")["id"], "partial",
        created_at="2026-12-20T00:00:00+00:00")
    assert state["blocked"] and not state["accepted"]


def test_register_form_offers_both_acceptance_boxes(app_client):
    # The fixture injection must not mask a template rename:
    # real users accept through these exact fields.
    client, _db = app_client
    page = client.get("/register").get_data(as_text=True)
    assert 'name="accept_beta" value="1"' in page
    assert 'name="accept_limits" value="1"' in page


def test_sentinel_blocked_records_no_acceptance(app_client):
    import sqlite3
    client, db = app_client
    client.post(
        "/register",
        data={"username": "norow",
              "password": "password123",
              "_test_no_beta_accept": "1"})
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT COUNT(*) FROM beta_acceptances"
            " WHERE username = 'norow'").fetchone()[0]
    assert rows == 0


def test_create_user_inside_request_not_auto_accepted(
        app_client):
    # Request-context seeding mirrors app registration: no
    # fixture acceptance, gate stays closed.
    client, db = app_client
    client.get("/")
    app = client.application
    with app.test_request_context("/register", method="POST"):
        uid = store.create_user(
            db, "inrequest", auth.hash_password("password123"))
    state = pilot.beta_acceptance_state(
        db, uid, "inrequest",
        created_at="2026-12-20T00:00:00+00:00")
    assert state["blocked"] and not state["accepted"]
