"""Track CS: two real conversations, anchor times, clamp.

The rendered harness seeds a second real support
conversation with parked reply versions, so the
per-section stale-salt hint is proven on two
production-rendered sections instead of a DOM clone.
The reset history window anchor shows the admin
timezone beside UTC, and a bogus paging cursor clamps
to the nearest page with a notice instead of showing
an empty page.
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


def counts(page):
    return [int(n) for n in re.findall(
        r"clearing a count of (\d+)", page)]


def test_window_anchor_in_admin_timezone(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 30)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE users SET timezone ="
            " 'America/Los_Angeles' WHERE id = ?", (uid,))
        conn.commit()
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    # The anchor names both ends of the window in UTC
    # with the admin timezone beside each end, matching
    # the rows below it.
    assert (
        "Showing resets from 2026-12-14 01:29 UTC"
        " (2026-12-13 17:29 America/Los_Angeles)"
        " to 2026-12-14 01:05 UTC"
        " (2026-12-13 17:05 America/Los_Angeles)."
    ) in page


def test_cursor_past_newest_clamps_with_notice(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 60)
    for query in ("?after=999999999",
                  "?before=999999999",
                  "?before=abc",
                  "?after=-3",
                  "?before=10&after=20"):
        page = client.get(
            "/admin/support/source-fallback-resets"
            + query).get_data(as_text=True)
        # Nearest page is the newest page, never empty,
        # and the clamp is stated, not silent.
        assert counts(page) == list(range(159, 134, -1)), \
            query
        assert "newest page" in page, query
        assert 'role="status"' in page, query
    # A valid cursor shows no notice.
    page = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert "paging link" not in page


def test_cursor_past_oldest_clamps_with_notice(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 60)
    with sqlite3.connect(db) as conn:
        min_id = conn.execute(
            "SELECT MIN(id) FROM audit_log WHERE"
            " event_type ="
            " 'support_source_fallback_reset'"
        ).fetchone()[0]
    queries = ["?before=1"]
    if min_id > 1:
        queries.append(f"?after={min_id - 1}")
    for query in queries:
        page = client.get(
            "/admin/support/source-fallback-resets"
            + query).get_data(as_text=True)
        # Nearest page is the oldest page.
        assert counts(page) == list(range(124, 99, -1)), \
            query
        assert "oldest page" in page, query
        assert 'role="status"' in page, query


def test_second_real_conversation_seeded_and_proven():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    # The seed creates the second thread, with parked
    # reply versions, before the main thread so the
    # main thread still sorts first on the admin page.
    assert "Second proof support thread" in proof
    assert "Older second parked reply version." in proof
    assert "Newest second parked reply version." in proof
    assert proof.index(
        "Second proof support thread") < proof.index(
        "'Proof support thread'")
    # The two-section step drives the real second
    # section by subject and never clones a section.
    block = driver.split(
        "Per-section stale hint (tracks CQ/CS)")[1]
    block = block.split("Two real tabs (track CH)")[0]
    assert "Second proof support thread" in block
    assert "cloneNode" not in block
    assert 'step("admin-stale-salt-two-sections"' in block
    assert '"admin-stale-salt-two-sections"' in proof
