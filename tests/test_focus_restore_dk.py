"""Track DK: focus after restore.

The restore reload dropped keyboard focus at the page
top. A one-time session flash now marks the restored
box, app.js focuses it, and a status beside it names
the version. Ordinary loads never steal focus.
"""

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
        data={"username": "tester",
              "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    events.main(["set-admin", "--db", db,
                 "--username", "tester"])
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


def older_draft_id(db, mid, kind="reply"):
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT id FROM support_drafts"
            " WHERE message_id=? AND kind=?"
            " AND discarded_at IS NULL"
            " ORDER BY created_at DESC, id DESC",
            (mid, kind)).fetchall()
    assert len(rows) >= 2
    return rows[1][0]


def test_reply_restore_focuses_box_once(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older reply text here.")
    park(client, mid, "Newer reply text here.")
    draft_id = older_draft_id(db, mid)
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": draft_id},
        follow_redirects=True).get_data(as_text=True)
    assert page.count('data-restore-focus="1"') == 1
    assert re.search(
        r"Reply version #%d restored into this box: "
        r"Older reply text here\." % draft_id, page)
    # Track DM: no aria-describedby, the live region
    # announces the status once instead of twice.
    assert 'aria-describedby="restore-focus-status' \
        not in page
    # Refresh: flash popped, no focus steal.
    again = client.get(
        "/admin/support").get_data(as_text=True)
    assert "data-restore-focus" not in again
    assert "restored into this box" not in again


def test_note_restore_focuses_note_box(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older note text here.", kind="note")
    park(client, mid, "Newer note text here.", kind="note")
    draft_id = older_draft_id(db, mid, kind="note")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "note", "draft_id": draft_id},
        follow_redirects=True).get_data(as_text=True)
    assert page.count('data-restore-focus="1"') == 1
    assert re.search(
        r"Note version #%d restored into this box: "
        r"Older note text here\." % draft_id, page)


def test_ordinary_and_crafted_loads_never_focus(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Some reply text.")
    for url in (
            "/admin/support",
            "/admin/support?done=draft_restored",
            "/admin/support?done=draft_restored"
            "&focus_kind=reply&focus_draft=1"):
        page = client.get(url).get_data(as_text=True)
        assert "data-restore-focus" not in page, url


def test_focus_pins_and_harness():
    js = (ROOT / "static" / "app.js").read_text()
    assert "[data-restore-focus]" in js
    assert "restoreBox.focus()" in js
    driver = (
        ROOT / "scripts"
        / "rendered_proof_driver.js").read_text()
    assert driver.count("restoreFocused") >= 4
    assert "restored into this box: Older second " \
        "parked reply version" in driver
    assert "restored into this box: Older second " \
        "parked note version" in driver


def test_flash_bound_to_its_own_load(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older reply text here.")
    park(client, mid, "Newer reply text here.")
    draft_id = older_draft_id(db, mid)
    resp = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": draft_id})
    location = resp.headers["Location"]
    assert "focus_nonce=" in location
    # Another tab load without the nonce neither
    # consumes the flash nor steals focus.
    other = client.get(
        "/admin/support").get_data(as_text=True)
    assert "data-restore-focus" not in other
    page = client.get(location).get_data(as_text=True)
    assert page.count('data-restore-focus="1"') == 1
    # Replay of the same link: nonce is single-use.
    replay = client.get(location).get_data(as_text=True)
    assert "data-restore-focus" not in replay


def test_replaced_draft_earns_no_focus(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older reply text here.")
    park(client, mid, "Newer reply text here.")
    draft_id = older_draft_id(db, mid)
    resp = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": draft_id})
    location = resp.headers["Location"]
    park(client, mid, "Replacement reply text.")
    page = client.get(location).get_data(as_text=True)
    assert "data-restore-focus" not in page
    assert "restored into this box" not in page
