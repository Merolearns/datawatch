"""Track CQ: newer pagination, per-section stale hint.

The full reset history page steps both directions by
audit id, stable under inserts. The stale-salt hint
shows once per conversation section, so a second stale
conversation on the same page still gets its hint,
proven in the rendered harness with two sections.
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


def test_newer_step_round_trip(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 60)
    page1 = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    assert counts(page1) == list(range(159, 134, -1))
    assert "Newer resets" not in page1
    older = re.search(r"before=(\d+)", page1).group(1)
    page2 = client.get(
        "/admin/support/source-fallback-resets"
        f"?before={older}").get_data(as_text=True)
    assert counts(page2) == list(range(134, 109, -1))
    newer = re.search(r"after=(\d+)", page2).group(1)
    assert "Newer resets" in page2
    back = client.get(
        "/admin/support/source-fallback-resets"
        f"?after={newer}").get_data(as_text=True)
    assert counts(back) == list(range(159, 134, -1))
    assert "Newer resets" not in back
    # Deepest page steps newer one page at a time.
    older2 = re.search(r"before=(\d+)", page2).group(1)
    page3 = client.get(
        "/admin/support/source-fallback-resets"
        f"?before={older2}").get_data(as_text=True)
    assert counts(page3) == list(range(109, 99, -1))
    newer3 = re.search(r"after=(\d+)", page3).group(1)
    back2 = client.get(
        "/admin/support/source-fallback-resets"
        f"?after={newer3}").get_data(as_text=True)
    assert counts(back2) == list(range(134, 109, -1))


def test_newer_stable_under_inserts(app_client):
    app, client, db, uid = setup_admin(app_client)
    seed_resets(db, uid, 60)
    page1 = client.get(
        "/admin/support/source-fallback-resets"
    ).get_data(as_text=True)
    older = re.search(r"before=(\d+)", page1).group(1)
    page2 = client.get(
        "/admin/support/source-fallback-resets"
        f"?before={older}").get_data(as_text=True)
    newer = re.search(r"after=(\d+)", page2).group(1)
    # A reset lands mid-browse: the newer step still
    # returns the same page, not a shifted one.
    seed_resets(db, uid, 1, start=999)
    back = client.get(
        "/admin/support/source-fallback-resets"
        f"?after={newer}").get_data(as_text=True)
    assert counts(back) == list(range(159, 134, -1))
    assert 999 not in counts(back)
    # Bogus cursors clamp to the nearest page with a
    # notice (track CS), never an empty page.
    bogus = client.get(
        "/admin/support/source-fallback-resets"
        "?after=999999999").get_data(as_text=True)
    assert counts(bogus) == [999] + list(range(159, 135, -1))
    assert "newest page" in bogus


def test_per_section_hint_pinned():
    js = (ROOT / "static" / "app.js").read_text()
    assert "new Set()" in js
    assert "staleSaltHintShown.has(" in js
    assert "staleSaltHintShown.add(" in js
    assert "staleSaltHintShown = true" not in js
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-stale-salt-two-sections"' in proof
    assert 'step("admin-stale-salt-two-sections"' in driver
