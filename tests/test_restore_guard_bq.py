"""Track BQ: draft restore displacement guard and purge."""

import datetime
import re
import sqlite3

import pytest

import events
import monitor
import pilot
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


def live_bodies(db):
    return [b for _, b, d in draft_rows(db) if d is None]


def test_restore_parks_displaced_form_text(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    older_id = [r[0] for r in draft_rows(db)
                if r[1] == "older version"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": str(older_id),
              "current_body": "typed but never parked"},
        follow_redirects=True).get_data(as_text=True)
    assert "nothing you typed was lost" in page
    # Restored version is in the form, displaced text kept.
    assert re.search(
        r'<textarea name="body"[^>]*>older version</textarea>',
        page)
    assert live_bodies(db)[0] == "older version"
    assert "typed but never parked" in live_bodies(db)
    assert "newest version" in live_bodies(db)


def test_restore_with_known_text_parks_nothing(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    older_id = [r[0] for r in draft_rows(db)
                if r[1] == "older version"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": str(older_id),
              "current_body": "newest version"},
        follow_redirects=True).get_data(as_text=True)
    # Track BU: known text reads as already kept, not lost.
    assert "already kept as an existing draft version" in page
    assert sorted(live_bodies(db)) == [
        "newest version", "older version"]


def test_undo_parks_displaced_form_text(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "discarded then back")
    draft_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True)
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(draft_id),
              "current_body": "fresh typing in the box"},
        follow_redirects=True).get_data(as_text=True)
    assert "nothing you typed was lost" in page
    assert re.search(
        r'<textarea name="body"[^>]*>'
        r'discarded then back</textarea>', page)
    assert "fresh typing in the box" in live_bodies(db)


def test_undo_deadline_shows_remaining_minutes(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "soon gone")
    draft_id = draft_rows(db)[0][0]
    page = client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True).get_data(as_text=True)
    assert re.search(
        r"Undo by\s+\d{2}:\d{2} UTC</strong>: that clock"
        r"\s+time is the\s+deadline \(about \d+ minutes"
        r"\s+left when this page\s+loaded", page)


def test_purge_expired_drafts_counts_and_keeps_live(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "still fresh")
    now = datetime.datetime.now(datetime.timezone.utc)
    old_live = (now - datetime.timedelta(days=8)).isoformat()
    old_discarded = (now - datetime.timedelta(
        minutes=pilot.DRAFT_UNDO_MINUTES + 5)).isoformat()
    recent_discarded = (now - datetime.timedelta(
        minutes=2)).isoformat()
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT operator_user_id FROM support_drafts"
        ).fetchone()[0]
        for body, created, discarded in (
                ("expired live", old_live, None),
                ("expired discarded", now.isoformat(),
                 old_discarded),
                ("recent discarded", now.isoformat(),
                 recent_discarded)):
            conn.execute(
                "INSERT INTO support_drafts"
                " (operator_user_id, message_id, kind, body,"
                " final, corrects_note_id, created_at,"
                " discarded_at) VALUES (?, ?, 'reply', ?, 0,"
                " NULL, ?, ?)",
                (uid, mid, body, created, discarded))
        conn.commit()
    assert monitor.purge_support_drafts(db) == 2
    bodies = [r[1] for r in draft_rows(db)]
    assert "still fresh" in bodies
    assert "recent discarded" in bodies
    assert "expired live" not in bodies
    assert "expired discarded" not in bodies
    # Second run is a no-op.
    assert pilot.purge_expired_drafts(db) == 0


def test_restore_at_cap_keeps_cap_and_target(app_client):
    app, client, db, mid = setup_admin(app_client)
    for i in range(pilot.DRAFT_VERSION_CAP):
        park(client, mid, f"version {i}")
    oldest_id = [r[0] for r in draft_rows(db)
                  if r[1] == "version 0"][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": str(oldest_id),
              "current_body": "displaced at cap"},
        follow_redirects=True).get_data(as_text=True)
    assert "nothing you typed was lost" in page
    bodies = live_bodies(db)
    assert len(bodies) == pilot.DRAFT_VERSION_CAP
    assert bodies[0] == "version 0"
    assert "displaced at cap" in bodies
