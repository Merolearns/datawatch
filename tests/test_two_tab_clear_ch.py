"""Track CH: two-tab clear proof, fallback counter reset.

The cross-tab clear is proven between two real tabs in
the rendered harness (sender clear crosses via the real
storage event, a different paste survives, undo in the
receiving tab restores only there), and the draft source
fallback counter can be reset by an admin once looked
into, with an audit entry recording who reset it and the
count it cleared.
"""

import json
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


def seed_fallback(db, total):
    import pilot
    conn = pilot._connect(db)
    conn.execute(
        "INSERT INTO support_source_fallback_counter"
        " (id, total, last_at) VALUES (1, ?,"
        " '2026-12-14T01:02:03+00:00')"
        " ON CONFLICT(id) DO UPDATE SET"
        " total = excluded.total,"
        " last_at = excluded.last_at", (total,))
    conn.commit()
    conn.close()


def fallback_row(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT total, last_at FROM"
            " support_source_fallback_counter WHERE id=1"
        ).fetchone()


def test_fallback_counter_reset_with_audit(app_client):
    app, client, db, mid = setup_admin(app_client)
    seed_fallback(db, 4)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "fallback: 4 parked" in page
    assert "Reset fallback counter" in page
    assert "source-fallback-reset" in page
    page = client.post(
        "/admin/support/source-fallback-reset",
        follow_redirects=True).get_data(as_text=True)
    assert "counted from zero and shown here" in page
    assert "Reset fallback counter" not in page
    assert fallback_row(db) == (0, None)
    # Audit records who reset it and the count cleared,
    # and nothing else about the fallbacks.
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT actor_user_id, summary, metadata_json"
            " FROM audit_log WHERE event_type ="
            " 'support_source_fallback_reset'").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == uid
    assert json.loads(rows[0][2]) == {
        "previous_total": 4,
        "previous_last_at": "2026-12-14T01:02:03+00:00"}
    # Resetting again at zero is a no-op: no second
    # audit entry, so repeated posts cannot flood it.
    client.post("/admin/support/source-fallback-reset",
                follow_redirects=True)
    assert fallback_row(db) == (0, None)
    with sqlite3.connect(db) as conn:
        totals = [json.loads(r[0])["previous_total"]
                  for r in conn.execute(
                      "SELECT metadata_json FROM audit_log"
                      " WHERE event_type ="
                      " 'support_source_fallback_reset'"
                      " ORDER BY id")]
    assert totals == [4]
    # A fresh fallback after the reset counts from zero
    # and the reset control returns with it.
    seed_fallback(db, 1)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "fallback: 1 parked" in page
    assert "Reset fallback counter" in page
    # The fresh count carries its baseline context.
    assert "Last reset" in page
    assert "clearing a count of 4" in page


def test_fallback_reset_admin_only(app_client):
    app, client, db, mid = setup_admin(app_client)
    seed_fallback(db, 2)
    client.post("/logout", follow_redirects=True)
    # Signed out: no reset, count untouched.
    resp = client.post(
        "/admin/support/source-fallback-reset")
    assert resp.status_code in (302, 404)
    assert fallback_row(db)[0] == 2
    # Signed in but not admin: hidden like the rest of
    # the admin surface, count untouched.
    client.post(
        "/register",
        data={"username": "regular",
              "password": "password123"},
        follow_redirects=True)
    resp = client.post(
        "/admin/support/source-fallback-reset")
    assert resp.status_code == 404
    assert fallback_row(db)[0] == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE event_type ="
            " 'support_source_fallback_reset'"
        ).fetchone()[0] == 0


def test_two_tab_harness_steps_pinned():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-two-tab-clear"' in proof
    assert '"admin-two-tab-undo"' in proof
    assert 'step("admin-two-tab-clear"' in driver
    assert 'step("admin-two-tab-undo"' in driver
    # A real second tab on the same origin, closed
    # afterwards, not a synthetic storage event.
    assert '"Target.createTarget"' in driver
    assert '"Target.attachToTarget"' in driver
    assert '"Target.closeTarget"' in driver
    two_tab = driver.split("Two real tabs (track CH)")[1]
    two_tab = two_tab.split("admin-tab-stops")[0]
    assert "dispatchEvent(new StorageEvent" not in two_tab
    assert "twoTabDistinct" in two_tab
    assert "Cleared here too" in two_tab
    assert "Clear undone" in two_tab
