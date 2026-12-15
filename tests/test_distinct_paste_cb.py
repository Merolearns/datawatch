"""Track CB: distinct paste rescue.

Clear propagation is identical-only, and two different
pastes for one kind both park server-side instead of one
being stranded or overwritten.
"""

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


def live_bodies(db, kind="reply"):
    with sqlite3.connect(db) as conn:
        return [r[0] for r in conn.execute(
            "SELECT body FROM support_drafts"
            " WHERE kind=? AND discarded_at IS NULL",
            (kind,))]


def older_id(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM support_drafts"
            " WHERE body='older version'").fetchone()[0]


def test_restore_parks_distinct_extra_paste(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "paste from this section",
              "extra_current_body":
                  "different paste from another section",
              "other_body": ""},
        follow_redirects=True).get_data(as_text=True)
    bodies = live_bodies(db)
    assert "paste from this section" in bodies
    assert "different paste from another section" in bodies
    assert "nothing you typed was lost" in page
    assert "1 different paste from another section" in page
    assert "also saved as separate version below" in page


def test_extra_other_kind_parks_and_identical_dedupes(
        app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "newest version",
              "extra_current_body": "newest version",
              "other_body": "note paste here",
              "extra_other_body": "second note paste"},
        follow_redirects=True).get_data(as_text=True)
    # Identical extra matches the stored version: no
    # duplicate row, reply still reads already kept.
    assert live_bodies(db).count("newest version") == 1
    assert "reply box was already kept" in page
    notes = live_bodies(db, "note")
    assert "note paste here" in notes
    assert "second note paste" in notes


def test_extra_carry_capped(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    extras = [f"extra paste {i}" for i in range(9)]
    client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "main paste",
              "extra_current_body": extras,
              "other_body": ""},
        follow_redirects=True)
    bodies = live_bodies(db)
    parked_extras = [b for b in bodies
                     if b.startswith("extra paste")]
    # At most MAX_EXTRA_CARRY extras park; the version
    # cap may evict some, never park all nine.
    assert 0 < len(parked_extras) <= 3
    assert "extra paste 8" not in bodies


def test_app_js_identical_only_clear_and_extra_fields():
    js = (ROOT / "static" / "app.js").read_text()
    assert "lastCarryValue.trim()" in js
    assert "text in another " in js
    assert "as its own version when you continue" in js
    assert '"extra_" + which + "_body"' in js
    # The old unconditional sibling clear is gone.
    assert "if (other !== carry) other.value" not in js
    # Clear comparison is trimmed, extras do not stack
    # on repeated submits, and sibling collection is
    # scoped by conversation and semantic kind (both
    # carry attributes keyed by kind value, so opposite
    # form orientations cannot cross reply and note).
    assert "other.value.trim() ===" in js
    assert "data-extra-carry" in js
    assert "'[data-current-body=\"' + kind + '\"], ' +" in js
    assert "'[data-other-body=\"' + kind + '\"]'" in js
    assert "data-conversation" in js


def test_distinct_paste_harness_steps_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-distinct-clear-kept"' in proof
    assert '"admin-distinct-sync-both-parked"' in proof
    assert 'step("admin-distinct-clear-kept"' in driver
    assert 'step("admin-distinct-sync-both-parked"' in driver
    assert "Distinct paste A " in driver
    assert "Distinct paste B " in driver
