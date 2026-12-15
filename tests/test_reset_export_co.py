"""Track CO: full reset history page, local times, stale salt.

Every fallback counter reset is listable on its own
admin page, paginated by audit id so a reset landing
mid-browse cannot shift entries. Reset times show in
the admin's timezone beside UTC when one is set. A
cross-tab clear signal carries a salt fingerprint, so
a tab left open across a re-sign-in shows a reload
hint instead of silently keeping cleared text.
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
    return app, client, db, uid


def seed_resets(db, uid, count, start=100):
    with sqlite3.connect(db) as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO audit_log (actor_user_id,"
                " event_type, summary, metadata_json,"
                " created_at) VALUES (?,"
                " 'support_source_fallback_reset', 'reset',"
                " ?, ?)",
                (uid,
                 '{"previous_total": %d}' % (start + i),
                 "2026-12-14T01:%02d:00+00:00" % (i % 60)))
        conn.commit()


def test_full_reset_list_paginates(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 30)
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "30 resets recorded" in page
    # Newest first, 25 on the first page.
    assert "clearing a count of 129" in page
    assert "clearing a count of 105" in page
    assert "clearing a count of 104" not in page
    assert page.index("count of 129") < page.index(
        "count of 105")
    assert "Older resets" in page
    # Follow the cursor: the remaining five, no overlap.
    import re
    match = re.search(r"before=(\d+)", page)
    assert match
    older = client.get(
        "/admin/support/source-fallback-resets"
        "?before=" + match.group(1)).get_data(as_text=True)
    assert "clearing a count of 104" in older
    assert "clearing a count of 100" in older
    assert "clearing a count of 105" not in older
    assert "Older resets" not in older
    assert "Newest resets" in older
    # The support page links to the full list.
    support = client.get(
        "/admin/support").get_data(as_text=True)
    assert "See all resets" in support
    # A bogus cursor falls back to the newest page.
    bogus = client.get(
        "/admin/support/source-fallback-resets"
        "?before=abc").get_data(as_text=True)
    assert "clearing a count of 129" in bogus


def test_reset_list_admin_only_and_empty(app_client):
    app, client, db, uid = setup_admin(app_client)
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "No fallback counter resets recorded yet" in page
    client.post("/logout", follow_redirects=True)
    resp = client.get(
        "/admin/support/source-fallback-resets")
    assert resp.status_code in (302, 404)
    assert "Fallback counter resets" not in resp.get_data(
        as_text=True)


def test_reset_times_in_admin_timezone(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 1)
    # No timezone set: UTC stated, no local time.
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "2026-12-14 01:00 UTC" in page
    assert "America/Los_Angeles" not in page
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET timezone ="
            " 'America/Los_Angeles' WHERE id = ?", (uid,))
        conn.commit()
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    # 01:00 UTC is 17:00 the previous day in Los Angeles.
    assert "2026-12-14 01:00 UTC" in page
    assert "(2026-12-13 17:00 America/Los_Angeles)" in page
    # The support page history shows it too.
    support = client.get(
        "/admin/support").get_data(as_text=True)
    assert "(2026-12-13 17:00 America/Los_Angeles)" in support
    # A stored unknown zone falls back to UTC only.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET timezone = 'Not/AZone'"
            " WHERE id = ?", (uid,))
        conn.commit()
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "Not/AZone" not in page
    assert "2026-12-14 01:00 UTC" in page


def test_stale_salt_hint_pinned():
    js = (ROOT / "static" / "app.js").read_text()
    # Sender carries only a salt fingerprint, never the
    # salt itself.
    assert "carrySaltFingerprint" in js
    assert "salt_fp: saltFp" in js
    signal = js.split("JSON.stringify({ conversation:")[1]
    assert "carryClearSalt" not in signal.split("}")[0]
    # Receiver compares fingerprints and hints once,
    # clearing nothing on a mismatch.
    assert "showStaleSaltHint" in js
    assert "staleSaltHintShown" in js
    assert "older sign-in" in js
    assert "Reload this tab" in js
    hint = js.split("function showStaleSaltHint")[1]
    hint = hint.split("window.addEventListener")[0]
    assert "carry.value" not in hint
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-stale-salt-hint"' in proof
    assert 'step("admin-stale-salt-hint"' in driver
