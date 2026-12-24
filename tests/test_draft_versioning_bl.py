"""Track BL: draft versioning and chain collapse."""

import datetime
import re
import sqlite3

import pytest

import events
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
        # Live versions only; discarded ones wait out their
        # undo window (track BM) and are not listed here.
        return conn.execute(
            "SELECT id, body FROM support_drafts"
            " WHERE discarded_at IS NULL"
            " ORDER BY created_at DESC, id DESC").fetchall()


def admin_page(client):
    return client.get("/admin/support").get_data(as_text=True)


def test_differing_drafts_keep_both_and_pick_restores(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    park(client, mid, "tab one text")
    page = park(client, mid, "tab two text")
    # Both versions kept; newest restored, older listed.
    assert [b for _, b in draft_rows(db)] == [
        "tab two text", "tab one text"]
    assert "Other parked unsent" in page
    assert "tab one text" in page
    assert "Restore this version instead" in page
    older_id = draft_rows(db)[1][0]
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": str(older_id)},
        follow_redirects=True).get_data(as_text=True)
    # Picked version is now restored; the other is the older
    # version, nothing overwritten.
    assert "Older draft version restored" in page
    assert [b for _, b in draft_rows(db)] == [
        "tab one text", "tab two text"]
    assert re.search(
        r'<textarea name="body"[^>]*>tab one text</textarea>',
        page)
    # Re-parking identical text does not add a version.
    park(client, mid, "tab one text")
    assert len(draft_rows(db)) == 2


def test_draft_version_cap_drops_oldest(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    for i in range(7):
        park(client, mid, f"version {i}")
    bodies = [b for _, b in draft_rows(db)]
    assert bodies == [f"version {i}" for i in range(6, 1, -1)]


def test_posting_clears_only_restored_version(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    park(client, mid, "restored text")
    restored_id = draft_rows(db)[0][0]
    # Another tab parks a newer version after the form was
    # rendered with the restored one.
    park(client, mid, "newer parked text")
    page = client.post(
        f"/admin/support/{mid}/reply",
        data={"body": "restored text",
              "draft_id": str(restored_id)},
        follow_redirects=True).get_data(as_text=True)
    assert "Reply sent" in page
    assert "near-duplicate" in page
    # Only the restored version cleared; newer survives.
    assert [b for _, b in draft_rows(db)] == ["newer parked text"]
    # Discarding names one version too.
    newer_id = draft_rows(db)[0][0]
    park(client, mid, "third text")
    client.post(
        f"/admin/support/{mid}/draft-discard",
        data={"kind": "reply", "draft_id": str(newer_id)},
        follow_redirects=True)
    assert [b for _, b in draft_rows(db)] == ["third text"]


def test_superseded_notes_collapsed_current_visible(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))

    def add_note(body, corrects=None):
        data = {"body": body}
        if corrects is not None:
            data["corrects_note_id"] = str(corrects)
        return client.post(
            f"/admin/support/{mid}/note", data=data,
            follow_redirects=True).get_data(as_text=True)

    add_note("first guess")
    with sqlite3.connect(db) as conn:
        first = conn.execute(
            "SELECT id FROM support_notes").fetchone()[0]
    page = add_note("second guess", corrects=first)
    # Current note outside the disclosure, superseded inside.
    details_at = page.index("<details>")
    before, after = page[:details_at], page[details_at:]
    assert ": second guess</p>" in before
    assert ": first guess</p>" not in before
    assert ": first guess</p>" in after
    assert "Superseded notes (1)" in page
    assert "<summary>" in page
    # Chain summary stays visible above the disclosure.
    assert page.index("Correction chain:") < details_at


def test_retarget_reason_in_audit_and_history(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    for body in ("original", "correction"):
        client.post(f"/admin/support/{mid}/note",
                    data={"body": body}, follow_redirects=True)
    with sqlite3.connect(db) as conn:
        first, second = [r[0] for r in conn.execute(
            "SELECT id FROM support_notes ORDER BY id")]
    page = client.post(
        f"/admin/support/{mid}/note/{second}/corrects",
        data={"corrects_note_id": str(first),
              "reason": "linked to the wrong note before"},
        follow_redirects=True).get_data(as_text=True)
    assert "Correction link changed by tester" in page
    assert "linked to the wrong note before" in page
    with sqlite3.connect(db) as conn:
        meta = conn.execute(
            "SELECT metadata_json FROM audit_log"
            " WHERE event_type='support_note_correction_changed'"
        ).fetchone()[0]
    # Audit metadata is ids and booleans only; the reason
    # text stays in the admin history event.
    assert '"reason_given": true' in meta
    assert "linked to the wrong note before" not in meta
    # The user never sees the note-link history.
    user_page = client.get("/support").get_data(as_text=True)
    assert "linked to the wrong note before" not in user_page
    assert "Correction link changed" not in user_page


def test_bk_era_draft_table_migrates(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    uid = user_id(db)
    # The parked stamp is relative to now (track NP): a
    # fixed calendar date ages past the 7-day draft
    # expiry window and the migrated version is purged
    # on page load before it can be listed. Expiry runs
    # from the original parked stamp, including for
    # migrated versions: the migration carries the old
    # stamp over unchanged, by design.
    old_stamp = (datetime.datetime.now(
        datetime.timezone.utc)
        - datetime.timedelta(days=1)).isoformat()
    # Recreate the BK-era composite-key table with a row.
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE IF EXISTS support_drafts")
        conn.execute(
            "CREATE TABLE support_drafts ("
            " operator_user_id INTEGER NOT NULL,"
            " message_id INTEGER NOT NULL,"
            " kind TEXT NOT NULL, body TEXT NOT NULL,"
            " final INTEGER NOT NULL DEFAULT 0,"
            " corrects_note_id INTEGER,"
            " created_at TEXT NOT NULL,"
            " PRIMARY KEY (operator_user_id, message_id, kind))")
        conn.execute(
            "INSERT INTO support_drafts VALUES"
            " (?, ?, 'reply', 'old parked text', 0, NULL, ?)",
            (uid, mid, old_stamp))
        conn.commit()
    page = admin_page(client)
    assert "old parked text" in page
    park(client, mid, "new parked text")
    assert [b for _, b in draft_rows(db)] == [
        "new parked text", "old parked text"]


def test_draft_versions_scoped_to_operator(app_client):
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    park(client, mid, "private parked text")
    draft_id = draft_rows(db)[0][0]
    # A second operator cannot restore or discard it by id.
    other = app.test_client()
    register(other, username="second")
    make_admin(db, username="second")
    for route in ("draft-restore", "draft-discard"):
        other.post(
            f"/admin/support/{mid}/{route}",
            data={"kind": "reply", "draft_id": str(draft_id)},
            follow_redirects=True)
    assert [b for _, b in draft_rows(db)] == [
        "private parked text"]
    page = other.get("/admin/support").get_data(as_text=True)
    assert "private parked text" not in page
    # An old form without draft_id posting different text
    # leaves the unseen parked version alone.
    client.post(f"/admin/support/{mid}/reply",
                data={"body": "something else entirely"},
                follow_redirects=True)
    assert [b for _, b in draft_rows(db)] == [
        "private parked text"]


def test_draft_age_boundary_pinned(app_client):
    # Both sides of the 7-day expiry window (track NP):
    # a version just inside it is listed, a version just
    # past it is expired on page load. Stamps are built
    # relative to now so the pin cannot drift.
    app, client, db = app_client
    register(client)
    make_admin(db)
    mid = seed_message(db, user_id(db))
    mid2 = seed_message(db, user_id(db), subject="second")
    park(client, mid, "inside window text")
    park(client, mid2, "outside window text")
    now = datetime.datetime.now(datetime.timezone.utc)
    inside = (now - datetime.timedelta(days=7)
              + datetime.timedelta(hours=1)).isoformat()
    outside = (now - datetime.timedelta(days=7)
               - datetime.timedelta(hours=1)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE support_drafts SET created_at=?"
            " WHERE body='inside window text'", (inside,))
        conn.execute(
            "UPDATE support_drafts SET created_at=?"
            " WHERE body='outside window text'", (outside,))
        conn.commit()
    page = admin_page(client)
    assert "inside window text" in page
    assert "outside window text" not in page
    assert [b for _, b in draft_rows(db)] == [
        "inside window text"]
