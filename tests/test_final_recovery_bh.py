"""Track BH: reopen, correction notes, stale warning, signed snap."""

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


def thread_version(page):
    match = re.search(
        r'name="thread_version" value="([^"]+)"', page)
    assert match, "expected a thread_version field"
    return match.group(1)


def test_reopen_cycle_and_second_final(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    # Reopen on an open thread is refused plainly.
    page = client.post(
        f"/admin/support/{mid}/reopen", follow_redirects=True,
    ).get_data(as_text=True)
    assert "is not closed" in page
    # Close with a final reply, then reopen.
    client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "resolved", "final": "1"},
        follow_redirects=True,
    )
    page = client.post(
        f"/admin/support/{mid}/reopen",
        data={"reason": "closed in error"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Conversation reopened" in page
    assert "closed in error" in page
    assert "Closed with a final reply by tester" in page
    assert "Reopened by tester" in page
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT closed_at, handled_at FROM support_messages"
            " WHERE id=?", (mid,)).fetchone()
        assert row == (None, None)
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies WHERE final=1"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies WHERE was_final=1"
        ).fetchone()[0] == 1
        audit = conn.execute(
            "SELECT actor_user_id FROM audit_log"
            " WHERE event_type='support_thread_reopened'"
        ).fetchone()
        assert audit[0] == user_id(db)
    # The user can follow up again and sees the reopen note.
    page = client.post(
        f"/support/{mid}/follow-up",
        data={"body": "still broken"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "still broken" in page
    assert "was reopened by the beta operator" in page
    assert "closed in error" in page
    assert "final reply (later reopened)" in page
    # A second final close works after the reopen.
    page = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "fixed for real", "final": "1"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Final reply sent" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies WHERE final=1"
        ).fetchone()[0] == 1
        kinds = [r[0] for r in conn.execute(
            "SELECT event FROM support_events ORDER BY id")]
        assert kinds == ["closed", "reopened", "closed"]


def test_correction_note_links_and_bad_target(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    other = seed_message(db, user_id(db), subject="other")
    client.post(f"/admin/support/{mid}/note",
                data={"body": "first guess"}, follow_redirects=True)
    client.post(f"/admin/support/{other}/note",
                data={"body": "unrelated"}, follow_redirects=True)
    with sqlite3.connect(db) as conn:
        first, unrelated = [r[0] for r in conn.execute(
            "SELECT id FROM support_notes ORDER BY id")]
    page = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "correction: it was the import",
              "corrects_note_id": str(first)},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert f"correcting note #{first}" in page
    assert "This note corrects" in page
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT corrects_note_id FROM support_notes"
            " WHERE body LIKE 'correction%'").fetchone()
        assert row[0] == first
    # A note from another thread cannot be the target.
    page = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "wrong link",
              "corrects_note_id": str(unrelated)},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "does not belong to this conversation" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_notes"
            " WHERE body='wrong link'").fetchone()[0] == 0
    # Notes and their links stay out of the account export.
    export = store.export_account(db, user_id(db))
    assert "support_notes" not in export
    assert "correction" not in str(export)


def test_stale_warning_reply_and_confirm(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    page = client.get("/admin/support").get_data(as_text=True)
    version = thread_version(page)
    # The user adds a follow-up after the page loaded.
    client.post(f"/support/{mid}/follow-up",
                data={"body": "new detail"},
                follow_redirects=True)
    resp = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "operator answer",
              "thread_version": version},
    )
    assert resp.status_code == 409
    page = resp.get_data(as_text=True)
    assert "changed while you were writing" in page
    assert "new detail" in page
    assert "Nothing was sent yet" in page
    assert "Edit it here" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies"
            " WHERE body='operator answer'").fetchone()[0] == 0
    # Confirming posts it.
    fresh = thread_version(page)
    page = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "operator answer",
              "thread_version": fresh, "confirm_stale": "1"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Reply sent" in page
    assert "operator answer" in page


def test_stale_warning_note_and_current_version(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    page = client.get("/admin/support").get_data(as_text=True)
    version = thread_version(page)
    # A current version posts without a warning.
    page = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "first note", "thread_version": version},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Internal note added" in page
    # The old version now warns, naming the new note.
    resp = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "second note", "thread_version": version},
    )
    assert resp.status_code == 409
    page = resp.get_data(as_text=True)
    assert "New internal note by tester" in page
    assert "first note" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_notes"
            " WHERE body='second note'").fetchone()[0] == 0


def test_snapshot_signature_required(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    seed_message(db, user_id(db))
    page = client.get("/admin/support").get_data(as_text=True)
    match = re.search(r"snap=([0-9]+\.[0-9]+\.[0-9]+\.[0-9a-f]+)",
                      page)
    assert match, "expected a signed snapshot in the page"
    signed = match.group(1)
    # The signed snapshot is accepted as-is.
    page = client.get(
        f"/admin/support?snap={signed}").get_data(as_text=True)
    assert "help me" in page
    # Tampering with the ceilings breaks the signature and
    # falls back to a fresh snapshot instead of erroring.
    epoch, max_msg, max_reply, sig = signed.split(".")
    tampered = f"{epoch}.0.{max_reply}.{sig}"
    page = client.get(
        f"/admin/support?snap={tampered}").get_data(as_text=True)
    assert "help me" in page
    assert "1 messages" in page
    assert "paging link was invalid" in page
    # The old unsigned form is no longer accepted either.
    unsigned = f"{epoch}.{max_msg}.{max_reply}"
    with client.application.test_request_context():
        assert pilot._parse_snapshot(unsigned) is None
        assert pilot._parse_snapshot(signed) is not None


def test_events_deleted_with_account(app_client):
    client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    client.post(f"/admin/support/{mid}/reply",
                data={"body": "done", "final": "1"},
                follow_redirects=True)
    client.post(f"/admin/support/{mid}/reopen",
                follow_redirects=True)
    store.delete_account(db, user_id(db))
    with sqlite3.connect(db) as conn:
        for table in ("support_events", "support_notes",
                      "support_replies", "support_messages"):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
