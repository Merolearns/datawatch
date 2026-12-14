"""Track BE: support pagination, thread cap, operator notes."""

import json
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


def seed_messages(db, uid, count, handled=0):
    ids = []
    with sqlite3.connect(db) as conn:
        for i in range(count):
            cur = conn.execute(
                "INSERT INTO support_messages"
                " (user_id, subject, body, created_at, handled_at)"
                " VALUES (?, ?, 'b', '2026-12-13T00:00:00+00:00', ?)",
                (uid, f"subject-{i:02d}",
                 "2026-12-13T01:00:00+00:00" if i < handled else None),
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
    match = re.search(r'href="(/admin/support\?cursor=[^"]+)"', page)
    assert match, "expected a Next page cursor link"
    return match.group(1).replace("&amp;", "&")


def test_user_pagination_stable_with_counts(app_client):
    client, db = app_client
    register(client)
    seed_messages(db, user_id(db), pilot.USER_PAGE_SIZE + 2)
    page1 = client.get("/support").get_data(as_text=True)
    assert f"Showing {pilot.USER_PAGE_SIZE} of " \
        f"{pilot.USER_PAGE_SIZE + 2}" in page1
    assert "Page 1 of 2" in page1
    assert "Older messages" in page1
    assert "subject-00" not in page1
    page2 = client.get("/support?page=2").get_data(as_text=True)
    assert "Page 2 of 2" in page2
    assert "subject-00" in page2
    assert "subject-01" in page2
    assert "Newer messages" in page2
    # Out-of-range pages clamp instead of erroring.
    clamped = client.get("/support?page=99").get_data(as_text=True)
    assert "Page 2 of 2" in clamped
    # A reply on an old thread does not move it between pages:
    # ordering is by message id, which never changes.
    with sqlite3.connect(db) as conn:
        oldest = conn.execute(
            "SELECT MIN(id) FROM support_messages"
        ).fetchone()[0]
    seed_replies(db, oldest, 1, author="operator")
    page1 = client.get("/support").get_data(as_text=True)
    assert "subject-00" not in page1
    page2 = client.get("/support?page=2").get_data(as_text=True)
    assert "subject-00" in page2


def test_thread_cap_blocks_follow_up_and_operator_reply(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    (mid,) = seed_messages(db, user_id(db), 1)
    seed_replies(db, mid, pilot.MAX_THREAD_REPLIES)
    page = client.get("/support").get_data(as_text=True)
    assert "reached its limit" in page
    assert "Start a new message" in page
    assert "Send follow-up" not in page
    resp = client.post(
        f"/support/{mid}/follow-up", data={"body": "one more"},
        follow_redirects=True,
    )
    assert "follow-up was not sent" in resp.get_data(as_text=True)
    resp = client.post(
        f"/admin/support/{mid}/reply", data={"body": "one more"},
        follow_redirects=True,
    )
    assert "reply was not sent" in resp.get_data(as_text=True)
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM support_replies"
        ).fetchone()[0]
    assert count == pilot.MAX_THREAD_REPLIES
    # Internal notes still work on a full thread.
    client.post(f"/admin/support/{mid}/note",
                data={"body": "waiting on a fresh file"})
    admin = client.get("/admin/support").get_data(as_text=True)
    assert "waiting on a fresh file" in admin


def test_thread_cap_boundary_allows_last_reply(app_client):
    client, db = app_client
    register(client)
    (mid,) = seed_messages(db, user_id(db), 1)
    seed_replies(db, mid, pilot.MAX_THREAD_REPLIES - 1)
    client.post(f"/support/{mid}/follow-up",
                data={"body": "the last word"})
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM support_replies"
        ).fetchone()[0]
    assert count == pilot.MAX_THREAD_REPLIES


def test_operator_notes_isolated_from_user_and_export(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    (mid,) = seed_messages(db, user_id(db), 1)
    secret = "sk-" + "a" * 20
    client.post(
        f"/admin/support/{mid}/note",
        data={"body": f"check their key {secret} later"},
    )
    admin = client.get("/admin/support").get_data(as_text=True)
    assert "Internal note" in admin
    assert "never shown to the user" in admin
    assert secret not in admin  # redaction applies to notes too
    assert "[redacted]" in admin
    user_page = client.get("/support").get_data(as_text=True)
    assert "Internal note" not in user_page
    assert "check their key" not in user_page
    export = store.export_account(db, user_id(db))
    assert "check their key" not in json.dumps(export)
    assert "support_notes" not in export


def test_operator_note_requires_admin(app_client):
    client, db = app_client
    register(client)
    (mid,) = seed_messages(db, user_id(db), 1)
    resp = client.post(f"/admin/support/{mid}/note",
                       data={"body": "sneaky"})
    assert resp.status_code == 404
    with sqlite3.connect(db) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM support_notes"
        ).fetchone()[0]
    assert count == 0


def test_operator_notes_deleted_with_account(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    uid = user_id(db)
    (mid,) = seed_messages(db, uid, 1)
    client.post(f"/admin/support/{mid}/note",
                data={"body": "internal context"})
    assert store.delete_account(db, uid) is True
    with sqlite3.connect(db) as conn:
        for table in ("support_notes", "support_replies",
                      "support_messages"):
            count = conn.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            assert count == 0, table


def test_admin_cursor_no_skip_when_handling(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    total = pilot.ADMIN_PAGE_SIZE + 3
    ids = seed_messages(db, user_id(db), total)
    page1 = client.get("/admin/support").get_data(as_text=True)
    seen = set(re.findall(r"subject-\d+", page1))
    assert len(seen) == pilot.ADMIN_PAGE_SIZE
    # Handle a thread from page 1, then follow the cursor that
    # was issued before the change. Offset paging would skip
    # one open thread here; the cursor must not.
    client.post(f"/admin/support/{ids[-1]}/handled")
    page2 = client.get(next_href(page1)).get_data(as_text=True)
    rest = set(re.findall(r"subject-\d+", page2))
    # No open thread is skipped: every subject appears across
    # the two pages. The just-handled thread may reappear once
    # in the handled section; that is the only allowed overlap.
    assert len(seen | rest) == total
    assert seen & rest <= {f"subject-{total - 1:02d}"}
    assert "Next page" not in page2


def test_admin_cursor_walks_handled_after_open(app_client):
    client, db = app_client
    register(client)
    make_admin(client, db)
    # 3 handled (oldest), then a full page of open threads.
    seed_messages(db, user_id(db), pilot.ADMIN_PAGE_SIZE + 3,
                  handled=3)
    page1 = client.get("/admin/support").get_data(as_text=True)
    assert "3 unhandled" not in page1
    assert f"{pilot.ADMIN_PAGE_SIZE} unhandled" in page1
    assert "subject-00" not in page1  # handled sort last
    page2 = client.get(next_href(page1)).get_data(as_text=True)
    for i in range(3):
        assert f"subject-{i:02d}" in page2
    assert "Next page" not in page2
    # Malformed cursors land on the first page.
    for bad in ("bogus", "2.0.1", "0.-1.5", "0.0.0", "a.b.c"):
        page = client.get(
            f"/admin/support?cursor={bad}"
        ).get_data(as_text=True)
        assert "subject-00" not in page
