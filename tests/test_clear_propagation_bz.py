"""Track BZ: disclosure labels, no-JS paste wording,
clear propagation and cross-form sync harness steps."""

import sqlite3
from pathlib import Path

import pytest

import events
from app import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, app.test_client(), db


def setup_admin(app_client):
    app, client, db = app_client
    resp = client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    events.main(["set-admin", "--db", db, "--username", "tester"])
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, 'Invoice file rejected', 'b',"
            " '2026-12-14T00:00:00+00:00')", (uid,))
        conn.commit()
        mid = cur.lastrowid
    return app, client, db, mid


def park(client, mid, body, kind="reply"):
    return client.post(
        f"/admin/support/{mid}/stale-back",
        data={"body": body, "kind": kind},
        follow_redirects=True).get_data(as_text=True)


def test_disclosure_labels_name_subject(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "reply version one")
    park(client, mid, "reply version two")
    park(client, mid, "reply version three")
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT id FROM support_drafts ORDER BY id"
        ).fetchall()
    # Discard the older version so the page carries both a
    # discarded-group disclosure and a restore disclosure.
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": rows[0][0]},
        follow_redirects=True)
    page = client.get("/admin/support").get_data(as_text=True)
    assert "Before undoing the discard in" in page
    assert "Before restoring an older version in" in page
    assert page.count(
        "&ldquo;Invoice file rejected&rdquo;") >= 2
    assert f"(#{mid})" in page
    # Track CB wording: distinct pastes both survive,
    # clear propagation is identical-only.
    assert "both are saved as versions" in page
    assert "clears only identical text in other" in page
    assert "Invoice file rejected" in page
    # No disclosure summary is left generic per kind.
    assert "Before restoring: preserve text" not in page


def test_nojs_paste_wording_names_clicked_form(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "reply version one")
    park(client, mid, "reply version two")
    page = client.get("/admin/support").get_data(as_text=True)
    assert "Paste into the boxes directly below, then" in page
    assert "click restore or undo in this same section" in page
    assert "without" in page
    assert "JavaScript, text pasted in another section" in page
    assert "will not" in page


def test_clear_propagation_harness_steps_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-clear-propagation"' in proof
    assert '"admin-cross-form-sync"' in proof
    assert 'step("admin-clear-propagation"' in driver
    assert 'step("admin-cross-form-sync"' in driver
    assert "Cross-form paste " in driver
    assert "Discarded parked reply version." in proof
