"""Track BU: cross-kind displacement carry and grouping."""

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
            " VALUES (?, 'help me', 'b',"
            " '2026-12-14T00:00:00+00:00')", (uid,))
        conn.commit()
        mid = cur.lastrowid
    return app, client, db, mid


def park(client, mid, body, kind="reply"):
    return client.post(
        f"/admin/support/{mid}/stale-back",
        data={"body": body, "kind": kind},
        follow_redirects=True).get_data(as_text=True)


def draft_rows(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id, kind, body, discarded_at"
            " FROM support_drafts"
            " ORDER BY created_at DESC, id DESC").fetchall()


def test_restore_parks_both_boxes(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    older_id = [r[0] for r in draft_rows(db)
                if r[2] == "older version"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id,
              "current_body": "typed reply text",
              "other_body": "typed note text"},
        follow_redirects=True).get_data(as_text=True)
    rows = draft_rows(db)
    assert ("reply", "typed reply text") in [
        (r[1], r[2]) for r in rows if r[3] is None]
    assert ("note", "typed note text") in [
        (r[1], r[2]) for r in rows if r[3] is None]
    assert "reply box and the note box" in page
    assert "nothing you typed was lost" in page


def test_restore_parks_other_kind_only(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    older_id = [r[0] for r in draft_rows(db)
                if r[2] == "older version"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id,
              "current_body": "newest version",
              "other_body": "typed note text"},
        follow_redirects=True).get_data(as_text=True)
    rows = draft_rows(db)
    assert ("note", "typed note text") in [
        (r[1], r[2]) for r in rows if r[3] is None]
    # Notice names the note box, not both; reply text
    # matched a stored version, so it reads already kept.
    assert "typed in the note box" in page
    assert "reply box and the note box" not in page
    assert "reply box was already kept" in page


def test_undiscard_parks_other_kind(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "discarded reply")
    draft_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": draft_id},
        follow_redirects=True)
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": draft_id,
              "current_body": "",
              "other_body": "typed note text"},
        follow_redirects=True).get_data(as_text=True)
    rows = draft_rows(db)
    assert ("note", "typed note text") in [
        (r[1], r[2]) for r in rows if r[3] is None]
    assert "typed in the note box" in page


def test_one_disclosure_per_kind_list(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "version one")
    park(client, mid, "version two")
    park(client, mid, "version three")
    page = client.get("/admin/support").get_data(as_text=True)
    # Two older versions, one grouped restore form, one
    # preserve disclosure summary (one tab stop, not two).
    assert page.count("Restore this version instead") == 2
    assert page.count(
        "Before restoring an older version in") == 1
    assert page.count('name="other_body"') == 1
    assert "update or clear the matching field below" in page


def test_js_stale_paste_guard_pinned():
    js = (ROOT / "static" / "app.js").read_text()
    # Carry clears when the box it was pasted from empties,
    # and both carry fields fill on submit.
    assert "pastedWhileBoxHadText" in js
    assert 'carry.value = ""' in js
    assert '"current", "other"' in js
    assert 'boxes[i].name === "other_body"' in js


def test_harness_admin_tab_bound_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (
        ROOT / "scripts" / "rendered_proof_driver.js").read_text()
    assert '"admin-tab-stops"' in proof
    assert 'step("admin-tab-stops"' in driver
    assert "adminTabs.length <= 80" in driver
