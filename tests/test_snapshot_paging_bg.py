"""Track BG: snapshot paging, notes authorship, final reply."""

import re
import sqlite3

import pytest

import events
import pilot
import store
from app import create_app


@pytest.fixture
def app_client(tmp_path):
    db = str(tmp_path / "test.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client(), db


def register(client, username="tester"):
    resp = client.post(
        "/register",
        data={"username": username, "password": "password123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200


def make_admin(client, db, username="tester"):
    events.main(["set-admin", "--db", db, "--username", username])


def user_id(db, username="tester"):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM users WHERE username=?", (username,)
        ).fetchone()[0]


def seed_messages(db, uid, count):
    ids = []
    with sqlite3.connect(db) as conn:
        for i in range(count):
            cur = conn.execute(
                "INSERT INTO support_messages"
                " (user_id, subject, body, created_at)"
                " VALUES (?, ?, 'b', '2026-12-13T00:00:00+00:00')",
                (uid, f"subject-{i:02d}"),
            )
            ids.append(cur.lastrowid)
        conn.commit()
    return ids


def seed_replies(db, message_id, count, author="user"):
    with sqlite3.connect(db) as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO support_replies"
                " (message_id, author, body, created_at)"
                " VALUES (?, ?, ?, '2026-12-13T00:00:00+00:00')",
                (message_id, author, f"reply {i}"),
            )
        conn.commit()


def next_href(page):
    match = re.search(r'href="(/admin/support\?[^"]+)"', page)
    assert match, "expected a Next page link"
    return match.group(1).replace("&amp;", "&")


def subjects(page):
    return re.findall(r"subject-\d+", page)


def test_snapshot_paging_stable_under_new_replies(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    ids = seed_messages(db, user_id(db), pilot.ADMIN_PAGE_SIZE + 5)
    page1 = client.get("/admin/support").get_data(as_text=True)
    assert "snapshot" in page1
    assert "Refresh snapshot" in page1
    first_subjects = subjects(page1)
    assert len(first_subjects) == pilot.ADMIN_PAGE_SIZE
    href = next_href(page1)
    assert "snap=" in href and "cursor=" in href
    # New activity that would reorder a live list: a reply on
    # the oldest thread (page 2), a brand new message, and a
    # handled mark on a page-1 thread.
    seed_replies(db, ids[0], 1)
    seed_messages(db, user_id(db), 1)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE support_messages"
            " SET handled_at='2999-01-01T00:00:00+00:00'"
            " WHERE id=?", (ids[-1],))
        conn.commit()
    page2 = client.get(href).get_data(as_text=True)
    second_subjects = subjects(page2)
    # No overlap, no skip: the two pages cover the snapshot set.
    assert not set(first_subjects) & set(second_subjects)
    assert len(set(first_subjects) | set(second_subjects)) == \
        pilot.ADMIN_PAGE_SIZE + 5
    # Refresh starts a new snapshot that sees the new message.
    fresh = client.get("/admin/support").get_data(as_text=True)
    assert f"{pilot.ADMIN_PAGE_SIZE + 6} messages" in fresh


def test_snapshot_malformed_falls_back_to_first_page(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    seed_messages(db, user_id(db), 3)
    page = client.get(
        "/admin/support?snap=garbage&cursor=1.2.3"
    ).get_data(as_text=True)
    assert "subject-02" in page


def test_note_authorship_and_audit(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    ids = seed_messages(db, user_id(db), 1)
    resp = client.post(
        f"/admin/support/{ids[0]}/note",
        data={"body": "looks like a duplicate"},
        follow_redirects=True,
    )
    page = resp.get_data(as_text=True)
    assert "Internal note by tester" in page
    assert "Notes cannot be edited" in page
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        note = conn.execute(
            "SELECT author, body FROM support_notes").fetchone()
        assert note["author"] == "tester"
        audit = conn.execute(
            "SELECT event_type, actor_user_id, metadata_json"
            " FROM audit_log WHERE event_type='support_note_added'"
        ).fetchone()
        assert audit is not None
        assert audit["actor_user_id"] == user_id(db)
        assert "duplicate" not in audit["metadata_json"]
    # The user never sees the note or its author line.
    user_page = client.get("/support").get_data(as_text=True)
    assert "looks like a duplicate" not in user_page


def test_final_reply_at_cap_closes_thread(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    ids = seed_messages(db, user_id(db), 1)
    seed_replies(db, ids[0], pilot.MAX_THREAD_REPLIES)
    # Normal reply is refused at the cap.
    page = client.post(
        f"/admin/support/{ids[0]}/reply",
        data={"body": "one more"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Send final reply and close" in page
    # Final reply goes through once and closes the thread.
    page = client.post(
        f"/admin/support/{ids[0]}/reply",
        data={"body": "resolved, closing this", "final": "1"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Final reply sent" in page
    assert "final reply" in page
    with sqlite3.connect(db) as conn:
        finals = conn.execute(
            "SELECT COUNT(*) FROM support_replies WHERE final=1"
        ).fetchone()[0]
        closed = conn.execute(
            "SELECT closed_at, handled_at FROM support_messages"
            " WHERE id=?", (ids[0],)).fetchone()
    assert finals == 1
    assert closed[0] and closed[1]
    # A second final and a normal reply are both refused.
    for data in ({"body": "again", "final": "1"}, {"body": "again"}):
        page = client.post(
            f"/admin/support/{ids[0]}/reply", data=data,
            follow_redirects=True,
        ).get_data(as_text=True)
        assert "already closed" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies WHERE final=1"
        ).fetchone()[0] == 1
    # User follow-up is refused with the closed wording, and
    # the user page shows the closed state and final reply.
    page = client.post(
        f"/support/{ids[0]}/follow-up",
        data={"body": "wait, one more thing"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "is closed" in page
    assert "resolved, closing this" in page
    assert "Start a new message" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies"
            " WHERE body='wait, one more thing'"
        ).fetchone()[0] == 0


def test_final_reply_before_cap_and_export(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    ids = seed_messages(db, user_id(db), 1)
    client.post(
        f"/admin/support/{ids[0]}/reply",
        data={"body": "all done here", "final": "1"},
        follow_redirects=True,
    )
    export = store.export_account(db, user_id(db))
    assert export["support_messages"][0]["closed_at"]
    reply = export["support_replies"][0]
    assert reply["final"] == 1
    assert "support_notes" not in export
