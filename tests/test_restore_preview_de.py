"""Track DE: restore label preview.

Restore buttons carried minute-precision labels, so
versions parked within one minute shared an accessible
name. Labels now carry the version number, the parked
time to the second, and a short preview snippet.
"""

import datetime
import html
import re
import sqlite3
from pathlib import Path

import pytest

import events
import pilot
from app import create_app

ROOT = Path(__file__).resolve().parent.parent

LABEL_RE = re.compile(
    r'aria-label="(Restore (?:reply|note) version '
    r'#\d+(?: instead)?: [^"]*'
    r'\(parked \d{4}-\d{2}-\d{2} '
    r'\d{2}:\d{2}:\d{2} UTC\))"')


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


def test_label_preview_first_words_capped():
    assert pilot._draft_label_preview(
        "  hello   brave\nnew world  ") == (
            "hello brave new world")
    long_body = " ".join(["word"] * 40)
    preview = pilot._draft_label_preview(long_body)
    assert len(preview) <= (
        pilot.DRAFT_LABEL_PREVIEW_CHARS + 4)
    assert preview.endswith(" ...")
    assert pilot._draft_label_preview("") == (
        "(empty version)")
    assert pilot._draft_label_preview("   \n ") == (
        "(empty version)")
    one_long = "x" * 200
    preview = pilot._draft_label_preview(one_long)
    assert preview == "x" * 60 + " ..."


def test_same_minute_restore_labels_distinct(app_client):
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older same minute reply.")
    park(client, mid, "Middle same minute reply.")
    park(client, mid, "Newest same minute reply.")
    # All three parked inside one minute, seconds apart.
    # The minute is relative to now (track NP): a fixed
    # calendar date ages past the 7-day draft expiry
    # window and every version is purged on page load.
    base = (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=1)).replace(
                second=0, microsecond=0)
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT id, body FROM support_drafts"
            " ORDER BY id").fetchall()
        stamps = {
            "Older same minute reply.":
                base + datetime.timedelta(seconds=5),
            "Middle same minute reply.":
                base + datetime.timedelta(seconds=25),
            "Newest same minute reply.":
                base + datetime.timedelta(seconds=45),
        }
        for draft_id, body in rows:
            conn.execute(
                "UPDATE support_drafts SET created_at=?"
                " WHERE id=?",
                (stamps[body].isoformat(), draft_id))
        conn.commit()
    page = client.get("/admin/support").get_data(
        as_text=True)
    labels = LABEL_RE.findall(page)
    assert len(labels) == 2
    assert len(set(labels)) == 2
    # Same minute, different seconds and previews.
    prefix = base.strftime("%Y-%m-%d %H:%M:")
    assert all(prefix in label for label in labels)
    assert any(": Older same minute reply. (parked "
               in label for label in labels)
    assert any(": Middle same minute reply. (parked "
               in label for label in labels)


def test_same_minute_labels_age_boundary_pinned(app_client):
    # Both sides of the 7-day expiry window (track NP):
    # same-minute versions just inside it keep their two
    # distinct restore labels; just past it every version
    # is expired on page load and no labels remain.
    app, client, db, mid = setup_admin(app_client)
    park(client, mid, "Older same minute reply.")
    park(client, mid, "Middle same minute reply.")
    park(client, mid, "Newest same minute reply.")
    offsets = {
        "Older same minute reply.": 5,
        "Middle same minute reply.": 25,
        "Newest same minute reply.": 45,
    }

    def restamp(base):
        with sqlite3.connect(db) as conn:
            rows = conn.execute(
                "SELECT id, body FROM support_drafts"
                " ORDER BY id").fetchall()
            for draft_id, body in rows:
                stamp = (base + datetime.timedelta(
                    seconds=offsets[body])).isoformat()
                conn.execute(
                    "UPDATE support_drafts SET created_at=?"
                    " WHERE id=?", (stamp, draft_id))
            conn.commit()

    now = datetime.datetime.now(datetime.timezone.utc)
    inside = (now - datetime.timedelta(days=7)
              + datetime.timedelta(hours=1)).replace(
                  second=0, microsecond=0)
    restamp(inside)
    page = client.get("/admin/support").get_data(
        as_text=True)
    labels = LABEL_RE.findall(page)
    assert len(labels) == 2
    assert len(set(labels)) == 2
    outside = (now - datetime.timedelta(days=7)
               - datetime.timedelta(hours=1)).replace(
                   second=0, microsecond=0)
    restamp(outside)
    page = client.get("/admin/support").get_data(
        as_text=True)
    assert LABEL_RE.findall(page) == []
    # Expired means deleted on page load, not just
    # hidden from the listing.
    with sqlite3.connect(db) as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM support_drafts"
        ).fetchone()[0]
    assert remaining == 0


def test_restore_label_escapes_preview(app_client):
    app, client, db, mid = setup_admin(app_client)
    evil = ('" onmouseover="alert(1) '
            '"><script>alert(2)</script> tail')
    park(client, mid, evil)
    park(client, mid, "Newest reply version.")
    page = client.get("/admin/support").get_data(
        as_text=True)
    labels = LABEL_RE.findall(page)
    assert len(labels) == 1
    # The raw markup never reaches the attribute; the
    # escaped form does, and unescaping round-trips.
    assert 'onmouseover="alert' not in labels[0]
    assert "<script>" not in labels[0]
    assert "&lt;script&gt;" in labels[0]
    assert evil in html.unescape(labels[0])


def test_harness_same_minute_seed_and_labels():
    proof = (ROOT / "scripts"
             / "rendered_proof.py").read_text()
    driver = (ROOT / "scripts"
              / "rendered_proof_driver.js").read_text()
    assert "Middle second parked reply version." in proof
    assert "Middle second parked note version." in proof
    assert "seconds=5" in proof
    assert "seconds=25" in proof
    assert "seconds=45" in proof
    assert "new Set(secondReplyLabels).size === 2" in driver
    assert "new Set(secondNoteLabels).size === 2" in driver
    assert "Older second parked reply version." in driver
    assert "Older second parked note version." in driver
    template = (ROOT / "templates"
                / "admin_support.html").read_text()
    # Both restore buttons (in-thread and orphan) carry
    # seconds and the preview snippet.
    assert template.count("old.label_preview") == 2
    assert template.count("old.label_time") == 2


def test_accessibility_statement_names_preview():
    page = (ROOT / "templates"
            / "accessibility.html").read_text()
    assert "short preview of its text" in page
    assert "same minute do not share one name" in page
    assert "December 15, 2026" in page


def test_label_time_normalizes_and_preview_strips_bidi():
    # Offset stamps convert to UTC, never mislabeled.
    assert pilot._draft_label_time(
        "2026-12-15T07:24:05-08:00") == (
            "2026-12-15 15:24:05 UTC")
    assert pilot._draft_label_time(
        "2026-12-15T07:24:05+00:00") == (
            "2026-12-15 07:24:05 UTC")
    assert pilot._draft_label_time(
        "2026-12-15T07:24:05") == (
            "2026-12-15 07:24:05 UTC")
    assert pilot._draft_label_time("garbage") == (
        "time not recorded")
    assert pilot._draft_label_time(None) == (
        "time not recorded")
    assert pilot._draft_label_preview(
        "safe \u202eevil\u2066 text") == "safe evil text"
    assert pilot._draft_label_preview(None) == (
        "(empty version)")
