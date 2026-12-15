"""Track BS: no-JS displacement field and deadline wording."""

import re
import sqlite3

import pytest

import events
from app import create_app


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
            "SELECT id, body, discarded_at FROM support_drafts"
            " ORDER BY created_at DESC, id DESC").fetchall()


def test_carry_field_is_a_nojs_disclosure(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.get("/admin/support").get_data(as_text=True)
    # Visible paste field inside a details disclosure, not a
    # hidden input only JavaScript can fill.
    assert "Before restoring an older version in" in page
    assert "preserve text" in page
    assert re.search(
        r'<textarea name="current_body"[^>]*'
        r'data-current-body="reply">', page)
    assert 'type="hidden" name="current_body"' not in page
    assert "saved as another draft version" in page
    assert "not sent" in page


def test_nojs_pasted_text_parks_on_restore(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    older_id = [r[0] for r in draft_rows(db)
                if r[1] == "older version"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": str(older_id),
              "current_body": "pasted without javascript"},
        follow_redirects=True).get_data(as_text=True)
    assert "nothing you typed was lost" in page
    bodies = [b for _, b, d in draft_rows(db) if d is None]
    assert "pasted without javascript" in bodies


def test_nojs_pasted_text_parks_on_undo(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "discard me")
    draft_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True)
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(draft_id),
              "current_body": "typed while discarded"},
        follow_redirects=True).get_data(as_text=True)
    assert "nothing you typed was lost" in page
    bodies = [b for _, b, d in draft_rows(db) if d is None]
    assert "typed while discarded" in bodies
    assert "discard me" in bodies


def test_undo_deadline_clock_time_is_prominent(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "discard me")
    draft_id = draft_rows(db)[0][0]
    page = client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True).get_data(as_text=True)
    assert re.search(
        r"<strong>Undo by\s+\d{2}:\d{2} UTC</strong>: that clock"
        r"\s+time is the\s+deadline", page)
    assert "trust the clock time if the page has been" in page
