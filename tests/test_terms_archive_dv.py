import hashlib
import os

import pytest

import pilot
import store
from app import create_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def test_archived_v1_page_exact_wording(app_client):
    client, _db = app_client
    resp = client.get("/beta-terms/v1")
    assert resp.status_code == 200
    assert resp.headers.get("X-Robots-Tag") == "noindex, nofollow"
    page = resp.get_data(as_text=True)
    assert "Archived version 1" in page
    assert "December 13, 2026" in page
    assert "Draft, version 1, December 13, 2026." in page
    assert 'href="/beta-terms"' in page
    info = pilot.beta_terms_archive_info(1)
    assert info["hash_short"] in page
    with open(os.path.join(
            ROOT, "templates", "beta_terms_v1.html"),
            "rb") as fh:
        expected = hashlib.sha256(fh.read()).hexdigest()
    assert info["hash"] == expected
    assert info["is_current"] is False


def test_archived_current_version_hash_matches_receipt(app_client):
    client, db = app_client
    client.post("/register", data={
        "username": "tester", "password": "password123",
        "accept_beta": "1", "accept_limits": "1",
    }, follow_redirects=True)
    user = store.get_user(db, "tester")
    receipt = pilot.beta_acceptance_receipt(
        db, user["id"], "tester")
    info = pilot.beta_terms_archive_info(
        pilot.BETA_TERMS_VERSION)
    assert info["is_current"] is True
    # The archived current version fingerprint is the
    # acceptance fingerprint on the receipt.
    assert info["hash_short"] == receipt["terms_hash_short"]
    page = client.get(info["url"]).get_data(as_text=True)
    assert "version 2, December 15, 2026" in page
    assert info["hash_short"] in page
    assert 'href="/beta-terms/v1"' in page


def test_current_terms_link_archive(app_client):
    client, _db = app_client
    page = client.get("/beta-terms").get_data(as_text=True)
    assert 'href="/beta-terms/v1"' in page
    assert 'href="/beta-terms/v2"' in page
    info = pilot.beta_terms_archive_info(
        pilot.BETA_TERMS_VERSION)
    assert info["hash_short"] in page


def test_receipt_links_exact_archived_version(app_client):
    client, db = app_client
    client.post("/register", data={
        "username": "tester", "password": "password123",
        "accept_beta": "1", "accept_limits": "1",
    }, follow_redirects=True)
    page = client.get("/account").get_data(as_text=True)
    assert 'href="/beta-terms/v2"' in page
    assert "beta terms version 2 (archived)" in page
    user = store.get_user(db, "tester")
    receipt = pilot.beta_acceptance_receipt(
        db, user["id"], "tester")
    assert receipt["archive_url"] == "/beta-terms/v2"


def test_unknown_version_plain_404(app_client):
    client, _db = app_client
    for path in ("/beta-terms/v0", "/beta-terms/v3",
                 "/beta-terms/v99"):
        assert client.get(path).status_code == 404
    assert pilot.beta_terms_archive_info(99) is None


def test_golden_hashes_and_frozen_v2_snapshot():
    # Literal golden hashes: recomputing from the template
    # under test cannot detect an accidental archive edit.
    assert pilot.beta_terms_archive_info(1)["hash"] == (
        "66698e05e7a99fe443cce47a7b6038d7785508964"
        "a37080d4e2ac85090082e80")
    assert pilot.beta_terms_archive_info(2)["hash"] == (
        "c5392b10a12c2d81725ebdcd1d9bf90cff5180ecb"
        "f75ef6e1845c8e4fa7c7432")
    # Current wording still exactly matches the frozen v2
    # snapshot; a future version must update both on purpose.
    with open(os.path.join(
            ROOT, "templates", "beta_terms.html"), "rb") as fh:
        current = fh.read()
    with open(os.path.join(
            ROOT, "templates", "beta_terms_v2.html"),
            "rb") as fh:
        assert fh.read() == current
    assert pilot._terms_hash() == (
        pilot.beta_terms_archive_info(2)["hash"])


def test_legacy_receipt_not_terms_changed(app_client):
    client, db = app_client
    client.post("/register", data={
        "username": "tester", "password": "password123",
        "accept_beta": "1", "accept_limits": "1",
    }, follow_redirects=True)
    user = store.get_user(db, "tester")
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE beta_acceptances SET terms_hash = ?",
            (pilot.BETA_TERMS_LEGACY_HASH,))
        conn.commit()
    receipt = pilot.beta_acceptance_receipt(
        db, user["id"], "tester")
    assert receipt["terms_changed"] is False


def test_unregistered_version_receipt_no_current_link(app_client):
    client, db = app_client
    client.post("/register", data={
        "username": "tester", "password": "password123",
        "accept_beta": "1", "accept_limits": "1",
    }, follow_redirects=True)
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE beta_acceptances SET version = 99")
        conn.commit()
    page = client.get("/account").get_data(as_text=True)
    assert "archived copy unavailable" in page
    assert 'href="/beta-terms/v99"' not in page
