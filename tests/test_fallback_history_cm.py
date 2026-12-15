"""Track CM: fallback reset history, salted clear signal.

Recent fallback counter resets stay visible with time,
prior count, and actor even when the counter sits at
zero, and the cross-tab clear signal hashes with a
per-session salt rendered only on the admin support
page, so the signal alone cannot be guessed back to a
short paste. A clear addressed to another conversation
clears nothing, proven in the rendered harness.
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
        data={"username": "tester", "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    events.main(["set-admin", "--db", db, "--username", "tester"])
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, 'help me', 'b',"
            " '2026-12-14T00:00:00+00:00')", (uid,))
        conn.commit()
    return app, client, db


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


def test_reset_history_visible_at_zero(app_client):
    app, client, db = setup_admin(app_client)
    # No resets yet: no history block at all.
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "fallback counter resets" not in page
    for total in (4, 2):
        seed_fallback(db, total)
        client.post(
            "/admin/support/source-fallback-reset",
            follow_redirects=True)
    # At zero the history still shows, newest first,
    # with who reset it and what each reset cleared.
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "counter is at zero" in page
    assert "fallback counter resets" in page
    assert "by tester, clearing a count of 2" in page
    assert "by tester, clearing a count of 4" in page
    assert page.index("count of 2") < page.index("count of 4")
    # The reset control itself stays hidden at zero.
    assert "Reset fallback counter" not in page
    # A fresh rise keeps the history beside the count.
    seed_fallback(db, 1)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "fallback: 1 parked" in page
    assert "fallback counter resets" in page
    assert "counter is at zero" not in page


def test_reset_history_capped_and_actor_safe(app_client):
    app, client, db = setup_admin(app_client)
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        for i in range(7):
            conn.execute(
                "INSERT INTO audit_log (actor_user_id,"
                " event_type, summary, metadata_json,"
                " created_at) VALUES (?,"
                " 'support_source_fallback_reset', 'reset',"
                " ?, ?)",
                (uid if i else 999999,
                 '{"previous_total": %d}' % (10 + i),
                 "2026-12-1%dT00:00:00+00:00" % i))
        conn.commit()
    page = client.get(
        "/admin/support").get_data(as_text=True)
    # Only the five newest resets render.
    assert "clearing a count of 16" in page
    assert "clearing a count of 12" in page
    assert "clearing a count of 11" not in page
    assert "clearing a count of 10" not in page
    # A hostile actor username renders escaped, never
    # as markup, on the admin page.
    with sqlite3.connect(db) as conn:
        cur = conn.execute(
            "INSERT INTO users (username, password_hash,"
            " created_at) VALUES (?, 'x',"
            " '2026-12-14T00:00:00+00:00')",
            ("<img src=x onerror=alert(1)>",))
        conn.execute(
            "INSERT INTO audit_log (actor_user_id,"
            " event_type, summary, metadata_json,"
            " created_at) VALUES (?,"
            " 'support_source_fallback_reset', 'reset',"
            " '{\"previous_total\": 3}',"
            " '2026-12-15T00:00:00+00:00')",
            (cur.lastrowid,))
        conn.commit()
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert "<img src=x onerror" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_carry_clear_salt_per_session(app_client):
    app, client, db = setup_admin(app_client)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    match = re.search(
        r'name="carry-clear-salt" content="([0-9a-f]{32})"',
        page)
    assert match, "salt meta missing on admin support"
    salt = match.group(1)
    # Same session, same salt: tabs of one session must
    # hash alike or the clear never matches.
    page = client.get(
        "/admin/support").get_data(as_text=True)
    assert 'content="%s"' % salt in page
    # The salt is not rendered on other pages.
    for path in ("/", "/support", "/account"):
        other = client.get(path).get_data(as_text=True)
        assert salt not in other
        assert "carry-clear-salt" not in other
    # A new sign-in mints a fresh salt.
    client.post("/logout", follow_redirects=True)
    client.post(
        "/login",
        data={"username": "tester",
              "password": "password123"},
        follow_redirects=True)
    page = client.get(
        "/admin/support").get_data(as_text=True)
    match = re.search(
        r'name="carry-clear-salt" content="([0-9a-f]{32})"',
        page)
    assert match and match.group(1) != salt


def test_salted_signal_and_isolation_pinned():
    js = (ROOT / "static" / "app.js").read_text()
    assert 'meta[name="carry-clear-salt"]' in js
    assert "carryClearSalt" in js
    # Salt prefixes the trimmed text; no unsalted hash
    # of the bare text remains, and a missing salt
    # means no sync rather than a plaintext fallback.
    assert "carryClearSalt" in js
    assert "conversation +" in js
    assert "kind + " in js
    assert "encode(text.trim())" not in js
    assert "if (!carryClearSalt" in js
    # The signal itself never carries the salt, only
    # its fingerprint (track CO).
    signal = js.split("JSON.stringify({ conversation:")[1]
    assert "carryClearSalt" not in signal.split("}")[0]
    assert "salt_fp" in signal.split("}")[0]
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-cross-tab-isolation"' in proof
    assert 'step("admin-cross-tab-isolation"' in driver
    iso = driver.split(
        "Second-conversation isolation (track CM)")[1]
    iso = iso.split("admin-two-tab-clear")[0]
    assert "999999" in iso
    assert "isolationText" in iso
    # The synthetic cross-tab signal hashes salted too,
    # matching what a real sender tab now sends.
    assert "carry-clear-salt" in driver
