"""Track BW: discarded grouping, cross-form carry sync."""

import re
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


def discard(client, mid, draft_id, kind="reply"):
    return client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": kind, "draft_id": draft_id},
        follow_redirects=True).get_data(as_text=True)


def test_discarded_grouped_one_disclosure_per_kind(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "reply version one")
    park(client, mid, "reply version two")
    park(client, mid, "note version one", kind="note")
    for row in draft_rows(db):
        discard(client, mid, row[0], kind=row[1])
    page = client.get("/admin/support").get_data(as_text=True)
    # One preserve disclosure per conversation+kind group,
    # not one per discarded version.
    assert page.count(
        "currently in the reply and note boxes") == 2
    assert page.count("draft-undiscard") == 2
    labels = re.findall(
        r'aria-label="Undo discard of [^"]+"', page)
    assert len(labels) == 3
    assert len(set(labels)) == 3
    assert page.count("Undo discard</button>") == 3
    assert "for\n  the conversation" in page or \
        "the conversation" in page
    assert 'data-conversation="' in page


def test_grouped_undiscard_restores_picked_version(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "first discarded")
    park(client, mid, "second discarded")
    rows = draft_rows(db)
    first_id = [r[0] for r in rows
                if r[2] == "first discarded"][0]
    for row in rows:
        discard(client, mid, row[0], kind=row[1])
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": first_id},
        follow_redirects=True).get_data(as_text=True)
    live = [r[2] for r in draft_rows(db) if r[3] is None]
    assert live == ["first discarded"]
    assert "Discard undone" in page


def test_cross_form_carry_sync_pinned():
    js = (ROOT / "static" / "app.js").read_text()
    assert "Cross-form sync (track BW)" in js
    assert "conversationCarries(carry, kind)" in js
    assert "data-conversation" in js
    assert "An intentional clear wins" in js


def test_stale_paste_harness_step_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-stale-paste-cleared"' in proof
    assert 'step("admin-stale-paste-cleared"' in driver
    assert "Paste cleared because the reply box was cleared" \
        in driver
