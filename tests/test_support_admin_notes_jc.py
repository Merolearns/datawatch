"""Track JC pins: admin note actions split from support_inbox."""

import sqlite3
import subprocess
import sys

import events
import support_admin_notes
import support_inbox
import support_routes
from app import create_app

MOVED = [
    "admin_support_note",
    "admin_support_note_corrects",
]

NOTE_ROUTES = {
    ("/admin/support/<int:message_id>/note", ("POST",),
     "pilot.admin_support_note"),
    ("/admin/support/<int:message_id>/note/<int:note_id>/corrects",
     ("POST",), "pilot.admin_support_note_corrects"),
}


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_inbox, name) is getattr(
            support_admin_notes, name), name
        assert getattr(support_routes, name) is getattr(
            support_admin_notes, name), name


def test_leaf_imports_without_support_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_admin_notes; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_note_routes_preserved_and_views_from_leaf(tmp_path):
    app = create_app(str(tmp_path / "jc.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert NOTE_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    for _, _, endpoint in NOTE_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "support_admin_notes", endpoint


def test_note_round_trip_and_signed_out_refusal(tmp_path):
    db = str(tmp_path / "jc.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    resp = client.post("/admin/support/1/note",
                       data={"body": "signed out"})
    assert resp.status_code in (302, 404)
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
        mid = conn.execute(
            "INSERT INTO support_messages"
            " (user_id, subject, body, created_at)"
            " VALUES (?, 's', 'b', '2026-12-17T00:00:00+00:00')",
            (uid,)).lastrowid
        conn.commit()
    resp = client.post(f"/admin/support/{mid}/note",
                       data={"body": "internal note"},
                       follow_redirects=True)
    assert resp.status_code == 200
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT body FROM support_notes WHERE message_id=?",
            (mid,)).fetchall()
    assert rows == [("internal note",)]
