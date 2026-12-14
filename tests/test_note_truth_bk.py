"""Track BK: note truth pointer, thread history, draft restore."""

import json
import re
import sqlite3

import pytest

import events
import store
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


def note_ids(db):
    with sqlite3.connect(db) as conn:
        return [r[0] for r in conn.execute(
            "SELECT id FROM support_notes ORDER BY id")]


def thread_version(page):
    match = re.search(
        r'name="thread_version" value="([^"]+)"', page)
    assert match, "expected a thread_version field"
    return match.group(1)


def add_note(client, mid, body, corrects=None):
    data = {"body": body}
    if corrects is not None:
        data["corrects_note_id"] = str(corrects)
    return client.post(
        f"/admin/support/{mid}/note", data=data,
        follow_redirects=True).get_data(as_text=True)


def test_chain_current_pointer(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    add_note(client, mid, "first guess")
    (first,) = note_ids(db)
    add_note(client, mid, "second guess", corrects=first)
    add_note(client, mid, "third guess", corrects=first)
    _, second, third = note_ids(db)
    page = add_note(client, mid, "final word", corrects=second)
    fourth = note_ids(db)[-1]
    # Branched chain: each branch keeps its own current
    # note, corrected notes are superseded.
    assert "Correction chain:" in page
    assert "Current versions:" in page
    assert f"note #{third}" in page and f"note #{fourth}" in page
    assert page.count("current version (latest correction)") == 2
    assert page.count("superseded (replaced") == 2
    assert "corrected by" in page
    assert f"note #{second}" in page and f"note #{third}" in page
    # A standalone note carries no chain label.
    other = seed_message(db, user_id(db), subject="other")
    page = add_note(client, other, "lonely note")
    assert "lonely note" in page
    assert page.count("Correction chain:") == 1


def test_unlink_retarget_and_audit(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    other = seed_message(db, user_id(db), subject="other")
    add_note(client, mid, "original")
    add_note(client, other, "unrelated")
    first, unrelated = note_ids(db)
    add_note(client, mid, "correction", corrects=first)
    correction = note_ids(db)[-1]

    def relink(note_id, target, message_id=None):
        return client.post(
            f"/admin/support/{message_id or mid}"
            f"/note/{note_id}/corrects",
            data={"corrects_note_id": target},
            follow_redirects=True).get_data(as_text=True)

    # Unlink: text unchanged, audit carries old and new ids.
    page = relink(correction, "")
    assert "Correction link updated" in page
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT body, corrects_note_id FROM support_notes"
            " WHERE id=?", (correction,)).fetchone()
        assert row == ("correction", None)
        meta = conn.execute(
            "SELECT metadata_json FROM audit_log WHERE"
            " event_type='support_note_correction_changed'"
        ).fetchone()[0]
        meta = json.loads(meta)
        assert meta["old_corrects_note_id"] == first
        assert meta["new_corrects_note_id"] is None
        assert "correction" not in json.dumps(
            {k: v for k, v in meta.items() if k != "note_id"})
    # Retarget back, then refusals: self, other thread, cycle.
    relink(correction, str(first))
    page = relink(correction, str(correction))
    assert "was not changed" in page
    page = relink(correction, str(unrelated))
    assert "was not changed" in page
    page = relink(first, str(correction))
    assert "was not changed" in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT corrects_note_id FROM support_notes"
            " WHERE id=?", (correction,)).fetchone()[0] == first
        assert conn.execute(
            "SELECT corrects_note_id FROM support_notes"
            " WHERE id=?", (first,)).fetchone()[0] is None
        assert conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE"
            " event_type='support_note_correction_changed'"
        ).fetchone()[0] == 2


def test_user_history_privacy(app_client):
    app, client, db = app_client
    register(client, "alice")
    operator = app.test_client()
    register(operator, "operator1")
    make_admin(db, "operator1")
    mid = seed_message(db, user_id(db, "alice"))
    add_note(operator, mid, "secret internal reasoning")
    operator.post(f"/admin/support/{mid}/reply",
                  data={"body": "all fixed", "final": "1"},
                  follow_redirects=True)
    operator.post(f"/admin/support/{mid}/reopen",
                  data={"reason": "closed in error"},
                  follow_redirects=True)
    page = client.get("/support").get_data(as_text=True)
    assert "closed by support" in page
    assert "was reopened by the beta operator" in page
    assert "closed in error" in page
    # No operator name, no note text, in the user history.
    assert "operator1" not in page
    assert "secret internal reasoning" not in page
    export = store.export_account(db, user_id(db, "alice"))
    assert "operator1" not in str(export)
    assert "secret internal reasoning" not in str(export)


def test_stale_go_back_preserves_reply(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    page = client.get("/admin/support").get_data(as_text=True)
    version = thread_version(page)
    client.post(f"/support/{mid}/follow-up",
                data={"body": "new detail"},
                follow_redirects=True)
    resp = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "draft answer", "thread_version": version})
    assert resp.status_code == 409
    assert "keeps your text" in resp.get_data(as_text=True)
    # Go back with edited text: it is restored into the form.
    page = client.post(
        f"/admin/support/{mid}/stale-back",
        data={"body": "edited draft answer", "kind": "reply",
              "final": "1"},
        follow_redirects=True).get_data(as_text=True)
    assert "reply to the user" in page
    assert "edited draft answer" in page
    assert 'value="1" checked' in page
    # Nothing was posted yet.
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_replies"
            " WHERE body LIKE '%draft answer%'").fetchone()[0] == 0
    # Posting clears the draft.
    page = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "edited draft answer"},
        follow_redirects=True).get_data(as_text=True)
    assert "Reply sent" in page
    assert "reply to the user" not in page
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_drafts").fetchone()[0] == 0


def test_stale_go_back_note_draft_and_discard(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    add_note(client, mid, "first note")
    (first,) = note_ids(db)
    page = client.post(
        f"/admin/support/{mid}/stale-back",
        data={"body": "parked correction", "kind": "note",
              "corrects_note_id": str(first)},
        follow_redirects=True).get_data(as_text=True)
    assert "private" in page and "operator note" in page
    assert "parked correction" in page
    assert f'value="{first}" selected' in page
    # Drafts never reach the account export.
    export = store.export_account(db, user_id(db))
    assert "parked correction" not in str(export)
    # Discard removes it from the form; track BM keeps it
    # recoverable in the undo panel for a short window.
    page = client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "note"},
        follow_redirects=True).get_data(as_text=True)
    assert "Unsent draft discarded" in page
    assert "Undo discard" in page
    assert "parked correction" in page
    # A fresh draft is deleted with the account.
    client.post(
        f"/admin/support/{mid}/stale-back",
        data={"body": "parked again", "kind": "note"},
        follow_redirects=True)
    store.delete_account(db, user_id(db))
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM support_drafts").fetchone()[0] == 0


def test_retarget_moves_thread_version(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    add_note(client, mid, "original")
    (first,) = note_ids(db)
    add_note(client, mid, "correction", corrects=first)
    correction = note_ids(db)[-1]
    page = client.get("/admin/support").get_data(as_text=True)
    version = thread_version(page)
    # An old five-part version still counts as current.
    old_version = version.rsplit(".", 1)[0]
    page = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "quiet note", "thread_version": old_version},
        follow_redirects=True).get_data(as_text=True)
    assert "Internal note added" in page
    # A retarget after page load makes the version stale.
    page = client.get("/admin/support").get_data(as_text=True)
    version = thread_version(page)
    client.post(
        f"/admin/support/{mid}/note/{correction}/corrects",
        data={"corrects_note_id": ""}, follow_redirects=True)
    resp = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "answer", "thread_version": version})
    assert resp.status_code == 409
