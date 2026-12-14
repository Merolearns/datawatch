"""Track BM: atomic draft parking and discard undo."""

import datetime
import re
import sqlite3
import threading

import pytest

import events
import pilot
from app import create_app


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, app.test_client(), db


def register(client, username="tester"):
    resp = client.post(
        "/register",
        data={"username": username, "password": "password123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def make_admin(db, username="tester"):
    events.main(["set-admin", "--db", db, "--username", username])


def user_id(db, username="tester"):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM users WHERE username=?", (username,)
        ).fetchone()[0]


def seed_message(db, uid, subject="help me"):
    with sqlite3.connect(db) as conn:
        cur = conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, ?, 'b', '2026-12-14T00:00:00+00:00')",
            (uid, subject),
        )
        conn.commit()
        return cur.lastrowid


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


def setup_admin(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    return app, client, db, mid


def test_concurrent_parks_respect_cap_and_dedupe(app_client):
    app, client, db, mid = setup_admin(app_client)
    uid = user_id(db)
    # Schema exists before threads race on it.
    pilot._connect(db).close()
    barrier = threading.Barrier(12)
    errors = []

    def worker(body):
        try:
            conn = sqlite3.connect(db, timeout=15)
            conn.row_factory = sqlite3.Row
            barrier.wait(timeout=15)
            pilot._save_draft(conn, uid, mid, "reply", body)
            conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(
        target=worker, args=(f"racing version {i}",))
        for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    bodies = live_bodies(db)
    # Atomic compare/insert/evict: exactly the cap survives,
    # never more, and no body is duplicated.
    assert len(bodies) == pilot.DRAFT_VERSION_CAP
    assert len(set(bodies)) == len(bodies)

    # Identical text racing itself keeps one version.
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM support_drafts")
        conn.commit()
    barrier = threading.Barrier(8)
    threads = [threading.Thread(
        target=worker, args=("same racing text",))
        for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert live_bodies(db) == ["same racing text"]


def test_discard_undo_within_window(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "keep me after all")
    draft_id = draft_rows(db)[0][0]
    page = client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "undo this below" in page
    assert "Undo discard" in page
    assert "keep me after all" in page
    # Not live: not restored into the reply form.
    assert not re.search(
        r'<textarea name="body"[^>]*>keep me after all</textarea>',
        page)
    assert live_bodies(db) == []
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "Discard undone" in page
    assert re.search(
        r'<textarea name="body"[^>]*>keep me after all</textarea>',
        page)
    assert live_bodies(db) == ["keep me after all"]


def test_undo_after_window_is_gone(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "too late text")
    draft_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True)
    stale = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(
                 minutes=pilot.DRAFT_UNDO_MINUTES + 1)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE support_drafts SET discarded_at=?",
            (stale,))
        conn.commit()
    # A late undo says the window ended and deletes it.
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "undo period ended" in page
    assert draft_rows(db) == []
    page = client.get("/admin/support").get_data(as_text=True)
    assert "Undo discard" not in page
    assert "too late text" not in page


def test_park_time_eviction_notice(app_client):
    app, client, db, mid = setup_admin(app_client)
    for i in range(pilot.DRAFT_VERSION_CAP):
        page = park(client, mid, f"version {i}")
        assert "moved the oldest" not in page
    page = park(client, mid, "one version too many")
    assert "moved the oldest version" in page
    assert live_bodies(db)[-1] == "version 1"
    # The evicted version is undoable, not deleted.
    assert "Undo discard" in page
    evicted_id = [i for i, b, d in draft_rows(db)
                  if b == "version 0" and d is not None][0]
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(evicted_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "Discard undone" in page
    assert live_bodies(db)[0] == "version 0"
    assert len(live_bodies(db)) == pilot.DRAFT_VERSION_CAP
    # Re-parking the newest text evicts nothing, says
    # nothing (version 0 is newest after the undo).
    page = park(client, mid, "version 0")
    assert "moved the oldest" not in page


def test_version_body_preview_with_expand(app_client):
    app, client, db, mid = setup_admin(app_client)
    long_body = ("first line of the draft\n"
                 "second line of the draft\n"
                 + "third line keeps going. " * 20
                 + "tail marker")
    park(client, mid, long_body)
    page = park(client, mid, "newer short text")
    # Older version lists a preview: first lines visible,
    # the tail only inside the expand disclosure.
    assert "first line of the draft" in page
    assert "Show full text" in page
    summary_at = page.index("Show full text")
    assert page.index("tail marker") > summary_at
    assert page.count("tail marker") == 1
    details = page[page.rindex("<details>", 0, summary_at):]
    assert "tail marker" in details.split("</details>")[0]


def test_discarded_survives_posting_and_undo_at_cap(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "discarded but recoverable")
    discarded_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(discarded_id)},
        follow_redirects=True)
    # Posting another version does not delete the discarded
    # one waiting out its undo window.
    park(client, mid, "posted text")
    posted_id = [i for i, b, d in draft_rows(db)
                 if b == "posted text"][0]
    client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "posted text",
              "draft_id": str(posted_id)},
        follow_redirects=True)
    assert [b for _, b, _ in draft_rows(db)] == [
        "discarded but recoverable"]
    # Fill to the cap, then undo: cap still holds and the
    # eviction is announced.
    for i in range(pilot.DRAFT_VERSION_CAP):
        park(client, mid, f"filler {i}")
    page = client.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(discarded_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "Discard undone" in page
    assert "moved the oldest version" in page
    bodies = live_bodies(db)
    assert len(bodies) == pilot.DRAFT_VERSION_CAP
    assert bodies[0] == "discarded but recoverable"
    assert "filler 0" not in bodies


def test_undo_scoped_to_operator(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "only mine to undo")
    draft_id = draft_rows(db)[0][0]
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True)
    other = app.test_client()
    register(other, username="second")
    make_admin(db, username="second")
    page = other.get("/admin/support").get_data(as_text=True)
    assert "only mine to undo" not in page
    other.post(
        f"/admin/support/{mid}/draft-undiscard",
        data={"kind": "reply", "draft_id": str(draft_id)},
        follow_redirects=True)
    # Still discarded, still recoverable by its operator.
    assert live_bodies(db) == []
    assert len(draft_rows(db)) == 1


def test_discarded_versions_capped(app_client):
    app, client, db, mid = setup_admin(app_client)
    for i in range(pilot.DRAFT_DISCARDED_CAP + 3):
        park(client, mid, f"discard me {i}")
        draft_id = [r[0] for r in draft_rows(db)
                    if r[1] == f"discard me {i}"][0]
        client.post(
            f"/admin/support/{mid}/draft-discard",
            data={"kind": "reply", "draft_id": str(draft_id)},
            follow_redirects=True)
    discarded = [b for _, b, d in draft_rows(db)
                 if d is not None]
    assert len(discarded) == pilot.DRAFT_DISCARDED_CAP
    assert "discard me 0" not in discarded
    assert f"discard me {pilot.DRAFT_DISCARDED_CAP + 2}" \
        in discarded
