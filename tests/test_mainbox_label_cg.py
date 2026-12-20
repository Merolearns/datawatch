"""Track CG: main-box label, fallback counting, undo.

Main-box parked versions are labeled as such, legacy
versions with no recorded source say so honestly instead
of implying an origin, missing or unknown source codes
fall back to "other" and are counted in aggregate, and a
cross-tab clear can be undone from its status line.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest

import events
import pilot
import support_routes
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


def sources(db):
    with sqlite3.connect(db) as conn:
        return dict(conn.execute(
            "SELECT body, source FROM support_drafts"
            " WHERE discarded_at IS NULL"))


def older_id(db, body="older version"):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT id FROM support_drafts WHERE body=?",
            (body,)).fetchone()[0]


def fallback_total(db):
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT total FROM"
            " support_source_fallback_counter WHERE id=1"
        ).fetchone()
    return row[0] if row else 0


def legacy_stamp(days_ago=1):
    # A legacy version is legacy because its source was
    # never recorded, not because of its age. The stamp is
    # relative to now so the row stays inside the draft
    # expiry window (DRAFT_MAX_AGE_DAYS) no matter when
    # the suite runs; a fixed calendar date rots into the
    # expiry purge and the row vanishes before the label
    # assertions run.
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=days_ago)).isoformat()


def test_main_box_labeled_legacy_honest(app_client):
    app, client, db, mid = setup_admin(app_client)
    # A legacy version with no recorded source, seeded
    # the way a pre-label database would hold it.
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at) VALUES (?, ?, 'reply',"
            " 'legacy version', ?)",
            (uid, mid, legacy_stamp()))
        conn.commit()
    page = park(client, mid, "main box version")
    page = park(client, mid, "note main version", kind="note")
    stored = sources(db)
    assert stored["main box version"] == "main"
    assert stored["note main version"] == "main"
    assert stored["legacy version"] is None
    assert "Parked from the main reply box" in page
    assert "Parked from the main note box" in page
    assert "Source not recorded: parked before source" \
        " labels existed." in page
    # Re-parking the legacy text from the main box does
    # not relabel the legacy row: its origin stays
    # unrecorded, and the new park is its own main-box
    # version.
    park(client, mid, "legacy version")
    with sqlite3.connect(db) as conn:
        rows = [r[0] for r in conn.execute(
            "SELECT source FROM support_drafts"
            " WHERE body='legacy version'"
            " AND discarded_at IS NULL ORDER BY id")]
    assert rows == [None, "main"]


def test_main_box_legacy_age_boundary_pinned(app_client):
    # Pin for the wall-clock rot that broke the legacy
    # label test: live drafts expire once they pass
    # DRAFT_MAX_AGE_DAYS, and loading the admin page is
    # what drops them. A legacy row just inside the
    # window survives parking and keeps its honest label;
    # one past the window is expired by the same page
    # load. Both stamps are relative, so this boundary is
    # exercised deliberately instead of by calendar drift.
    app, client, db, mid = setup_admin(app_client)
    max_age = support_routes.DRAFT_MAX_AGE_DAYS
    with sqlite3.connect(db) as conn:
        uid = conn.execute(
            "SELECT id FROM users WHERE username='tester'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at) VALUES (?, ?, 'reply',"
            " 'legacy inside window', ?)",
            (uid, mid, legacy_stamp(days_ago=max_age - 1)))
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at) VALUES (?, ?, 'reply',"
            " 'legacy past window', ?)",
            (uid, mid, legacy_stamp(days_ago=max_age + 1)))
        conn.commit()
    page = park(client, mid, "fresh park")
    stored = sources(db)
    assert stored["legacy inside window"] is None
    assert "legacy past window" not in stored
    assert "Source not recorded: parked before source" \
        " labels existed." in page


def test_main_source_field_and_fallback_counter(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "older version")
    park(client, mid, "newest version")
    # Box empty, preserve paste won the field: the
    # browser names that section and it is believed
    # within the allowlist.
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "preserve paste won",
              "current_body_source": "preserve",
              "other_body": ""},
        follow_redirects=True).get_data(as_text=True)
    assert sources(db)["preserve paste won"] == "preserve"
    assert fallback_total(db) == 0
    # Unknown extra code and a server-only also-found
    # code both fall back to other and are counted;
    # an empty extra with a bad code is not counted.
    page = client.post(
        f"/admin/support/{mid}/draft-restore",
        data={"kind": "reply", "draft_id": older_id(db),
              "current_body": "main text again",
              "extra_current_body": [
                  "mystery paste", "crafted also paste", ""],
              "extra_current_body_source": [
                  "bogus-code", "also-preserve", "bogus"],
              "other_body": "note main text",
              "other_body_source": "not-a-code"},
        follow_redirects=True).get_data(as_text=True)
    stored = sources(db)
    assert stored["mystery paste"] == "other"
    assert stored["crafted also paste"] == "other"
    assert stored["note main text"] == "other"
    assert stored["main text again"] == "main"
    assert fallback_total(db) == 3
    assert "fallback: 3 parked" in page
    assert "Only the count and" in page
    # The submitted codes themselves are stored nowhere.
    with sqlite3.connect(db) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master"
            " WHERE type='table'")]
        for table in tables:
            for row in conn.execute(
                    f"SELECT * FROM {table}"):
                assert "bogus-code" not in str(row)
                assert "not-a-code" not in str(row)


def test_check_migration_allows_main(tmp_path):
    # A database created with the pre-CG CHECK list must
    # accept main-box parks after migration, rows kept.
    db = str(tmp_path / "old.db")
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL,
                discarded_at TEXT,
                source TEXT CHECK (source IS NULL OR
                    source IN ('discarded', 'older',
                    'preserve', 'other', 'also-discarded',
                    'also-older', 'also-preserve',
                    'also-other'))
            )
            """)
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at) VALUES (1, 1, 'reply',"
            " 'kept row', '2026-12-13T00:00:00+00:00')")
        conn.commit()
    conn = pilot._connect(db)
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body,"
        " created_at, source) VALUES (1, 1, 'reply',"
        " 'main row', '2026-12-14T00:00:00+00:00',"
        " 'main')")
    conn.commit()
    rows = dict(conn.execute(
        "SELECT body, source FROM support_drafts"))
    conn.close()
    assert rows == {"kept row": None, "main row": "main"}


def test_app_js_undo_and_main_source():
    js = (ROOT / "static" / "app.js").read_text()
    # Undo button on the cross-tab status line, restores
    # only into a still-empty field, expires with the
    # status line lifetime.
    assert "offerCarryUndo" in js
    assert "data-carry-undo" in js
    assert "Undo clear" in js
    assert "Clear undone" in js
    assert "Undo skipped" in js
    assert "30000" in js
    # Main text names its origin on submit.
    assert 'which + "_body_source"' in js
    assert '? "main" : candidates[0].source' in js


def test_undo_harness_step_pinned():
    proof = (ROOT / "scripts" / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert '"admin-cross-tab-undo"' in proof
    assert 'step("admin-cross-tab-undo"' in driver
    assert "data-carry-undo" in driver
    assert "Clear undone" in driver
