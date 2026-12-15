"""Track CD: rescued version provenance, cross-tab clear.

Rescued extra pastes carry a server-validated source
code and are labeled in the version list; clearing a
preserve field broadcasts a hash-only signal so other
tabs clear identical text.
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


def sources(db):
    with sqlite3.connect(db) as conn:
        return dict(conn.execute(
            "SELECT body, source FROM support_drafts"
            " WHERE discarded_at IS NULL"))


def older_id(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM support_drafts"
            " WHERE body='older version'").fetchone()[0]


def test_rescued_extra_labeled_with_source(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "paste from this section",
              "extra_current_body":
                  "different paste from another section",
              "extra_current_body_source": "discarded",
              "other_body": "note paste here",
              "extra_other_body": "second note paste",
              "extra_other_body_source": "older"},
        follow_redirects=True).get_data(as_text=True)
    stored = sources(db)
    assert stored["different paste from another section"] \
        == "discarded"
    assert stored["second note paste"] == "older"
    # Main box text is not a rescue; since track CG it
    # carries its own main-box label instead of none.
    assert stored["paste from this section"] == "main"
    assert "Parked from the main reply box" in page
    assert "Rescued from the discarded versions" in page
    assert "Rescued from the older versions section" in page


def test_crafted_source_code_falls_back(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "main paste",
              "extra_current_body": "rescued paste",
              "extra_current_body_source":
                  "<script>alert(1)</script>",
              "other_body": ""},
        follow_redirects=True).get_data(as_text=True)
    assert sources(db)["rescued paste"] == "other"
    assert "Rescued from another part of" in page
    assert "alert(1)" not in page


def test_identical_extra_notes_source_without_duplicate(
        app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "newest version",
              "extra_current_body": "newest version",
              "extra_current_body_source": "preserve",
              "other_body": ""},
        follow_redirects=True).get_data(as_text=True)
    stored = sources(db)
    assert list(stored.values()).count(
        "also-preserve") == 1
    assert stored["newest version"] == "also-preserve"
    assert "Also found in the keep-text box" in page
    assert "no duplicate was created" in page


def test_app_js_cross_tab_clear_and_source_fields():
    js = (ROOT / "static" / "app.js").read_text()
    # Hash-only storage signal, identical-only, kind and
    # conversation scoped, status line in the cleared tab.
    assert "datawatch-carry-clear" in js
    assert 'addEventListener("storage"' in js
    assert "crypto.subtle.digest" in js
    assert "broadcastCarryClear" in js
    assert "Cleared here too" in js
    assert "hash !== signal.hash" in js
    assert "carry.value !== snapshot" in js
    assert "could not be synced" in js
    # The cleared text itself never crosses tabs.
    assert "text: text" not in js
    # Extras name their source section.
    assert '"extra_" + which + "_body_source"' in js
    assert '"draft-undiscard"' in js
    assert 'return "discarded"' in js
    assert 'return "older"' in js
    assert 'return "preserve"' in js


def test_provenance_harness_steps_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-opposite-orientation-rescue"' in proof
    assert '"admin-cross-tab-clear"' in proof
    assert 'step("admin-opposite-orientation-rescue"' in driver
    assert 'step("admin-cross-tab-clear"' in driver
    assert "Opposite note paste A " in driver
    assert "Cross-tab paste " in driver
    # Seed parks note versions so both orientations exist.
    assert "Older parked note version." in proof
    assert "Rescued from the discarded versions" in driver
