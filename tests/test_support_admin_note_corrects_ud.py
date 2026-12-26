"""Track UD pins: the correction-link retarget body lives in
support_admin_note_corrects.py; support_admin_notes keeps a
thin _admin_required wrapper under the original name so the
registered view's module home stays on support_admin_notes.
Behavior is unchanged: same URL, method, endpoint name,
redirects, database writes, events, and audit rows, and
internal notes stay invisible to users.
"""
import os
import pickle
import re
import sqlite3
import subprocess
import sys

import pytest

import support_admin_note_corrects as leaf
import support_admin_notes as notes
import support_inbox

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_leaf_function_module_home():
    assert leaf.admin_support_note_corrects.__module__ == (
        "support_admin_note_corrects")


def test_wrapper_keeps_resident_module_home():
    assert notes.admin_support_note_corrects.__module__ == (
        "support_admin_notes")


def test_identity_across_hops():
    import pilot
    import support_routes
    assert support_inbox.admin_support_note_corrects is (
        notes.admin_support_note_corrects)
    assert support_routes.admin_support_note_corrects is (
        notes.admin_support_note_corrects)
    assert pilot.admin_support_note_corrects is (
        notes.admin_support_note_corrects)
    # The wrapper is not the leaf body; it delegates to it.
    assert notes.admin_support_note_corrects is not (
        leaf.admin_support_note_corrects)


def test_leaf_import_loads_no_inbox_or_pilot():
    code = (
        "import sys; import support_admin_note_corrects; "
        "assert 'support_inbox' not in sys.modules; "
        "assert 'pilot' not in sys.modules; "
        "assert 'support_admin_notes' in sys.modules")
    subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                   check=True)


def test_both_import_orders_in_subprocesses():
    for first in ("support_admin_note_corrects",
                  "support_admin_notes"):
        code = (
            "import %s; "
            "import support_admin_notes as n; "
            "import support_admin_note_corrects as leaf; "
            "assert n.admin_support_note_corrects.__module__ "
            "== 'support_admin_notes'; "
            "assert leaf.admin_support_note_corrects.__module__ "
            "== 'support_admin_note_corrects'" % first)
        subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                       check=True)


def test_pickle_by_leaf_and_resident_paths():
    assert pickle.loads(pickle.dumps(
        leaf.admin_support_note_corrects, protocol=2)) is (
            leaf.admin_support_note_corrects)
    assert pickle.loads(pickle.dumps(
        notes.admin_support_note_corrects, protocol=2)) is (
            notes.admin_support_note_corrects)


TOKEN_RE = re.compile(r'name="csrf_token"[^>]*value="([^"]+)"')


def _scrape(html):
    m = TOKEN_RE.search(html)
    return m.group(1) if m else None


@pytest.fixture()
def seeded(tmp_path):
    import auth
    import store
    from app import create_app
    db = str(tmp_path / "probe.db")
    app = create_app(db)
    app.config["TESTING"] = True
    store.init_db(db)
    admin_id = store.create_user(
        db, "operator1", auth.hash_password("pw-admin"))
    user_id = store.create_user(
        db, "person1", auth.hash_password("pw-user"))
    conn = sqlite3.connect(db)
    conn.execute(
        "UPDATE users SET is_admin=1 WHERE id=?", (admin_id,))
    mid = conn.execute(
        "INSERT INTO support_messages (user_id, subject, body,"
        " created_at) VALUES (?, 'help', 'body text',"
        " '2026-01-01T00:00:00')", (user_id,)).lastrowid
    ids = {}
    prev = None
    for label in ("first", "second", "third"):
        prev = conn.execute(
            "INSERT INTO support_notes (message_id, author, body,"
            " created_at, corrects_note_id) VALUES (?,"
            " 'operator1', ?, '2026-01-01T01:00:00', ?)",
            (mid, "internal note " + label, prev)).lastrowid
        ids[label] = prev
    conn.commit()
    conn.close()
    return app, db, mid, ids


def _login(app, username, password):
    client = app.test_client()
    tok = _scrape(client.get("/login").get_data(as_text=True))
    client.post("/login", data={
        "username": username, "password": password,
        "csrf_token": tok})
    return client


def _admin_client(app):
    client = _login(app, "operator1", "pw-admin")
    tok = _scrape(client.get("/admin/support").get_data(
        as_text=True))
    return client, tok


def _post(client, tok, mid, note_id, data):
    payload = dict(data)
    payload["csrf_token"] = tok
    return client.post(
        "/admin/support/%d/note/%d/corrects" % (mid, note_id),
        data=payload)


def _links(db):
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT id, corrects_note_id FROM support_notes"
        " ORDER BY id").fetchall()
    events = conn.execute(
        "SELECT event, detail FROM support_events"
        " ORDER BY id").fetchall()
    audits = conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE event_type="
        "'support_note_correction_changed'").fetchone()[0]
    conn.close()
    return rows, events, audits


def test_retarget_round_trip(seeded):
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    r = _post(client, tok, mid, ids["third"],
              {"corrects_note_id": str(ids["first"]),
               "reason": "wrong target"})
    assert r.status_code == 302
    assert "done=note_link" in r.headers["Location"]
    rows, events, audits = _links(db)
    assert rows == [(ids["first"], None), (ids["second"],
                    ids["first"]), (ids["third"], ids["first"])]
    assert events == [(
        "note_link",
        "note #%d now corrects note #%d: wrong target"
        % (ids["third"], ids["first"]))]
    assert audits == 1


def test_cycle_and_self_link_refused(seeded):
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    before = _links(db)
    r = _post(client, tok, mid, ids["third"],
              {"corrects_note_id": str(ids["third"])})
    assert "bad_link=1" in r.headers["Location"]
    r = _post(client, tok, mid, ids["first"],
              {"corrects_note_id": str(ids["third"])})
    assert "bad_link=1" in r.headers["Location"]
    assert _links(db) == before


def test_unlink_round_trip(seeded):
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    r = _post(client, tok, mid, ids["second"],
              {"corrects_note_id": ""})
    assert "done=note_link" in r.headers["Location"]
    rows, events, audits = _links(db)
    assert rows[1] == (ids["second"], None)
    assert events[0][1].startswith(
        "note #%d now corrects no earlier note" % ids["second"])
    assert audits == 1


def test_missing_note_404_and_non_admin_404(seeded):
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    r = _post(client, tok, mid, 9999,
              {"corrects_note_id": str(ids["first"])})
    assert r.status_code == 404
    user_client = _login(app, "person1", "pw-user")
    tok2 = _scrape(user_client.get("/support").get_data(
        as_text=True))
    r = _post(user_client, tok2, mid, ids["third"],
              {"corrects_note_id": str(ids["first"])})
    assert r.status_code == 404


def test_notes_never_shown_to_user(seeded):
    app, db, mid, ids = seeded
    user_client = _login(app, "person1", "pw-user")
    page = user_client.get("/support").get_data(as_text=True)
    assert "internal note first" not in page
    assert "internal note second" not in page
    assert "internal note third" not in page


def test_resident_patch_governs_leaf_body(seeded, monkeypatch):
    # The leaf resolves _thread_version through
    # support_admin_notes at call time, so patching the
    # resident name changes the body's behavior.
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    monkeypatch.setattr(
        notes, "_thread_version", lambda conn, mid_: "sentinel")
    r = _post(client, tok, mid, ids["third"], {
        "corrects_note_id": str(ids["first"]),
        "thread_version": "anything"})
    assert "bad_link=1" in r.headers["Location"]


def test_wrapper_delegates_to_leaf(seeded, monkeypatch):
    app, db, mid, ids = seeded
    client, tok = _admin_client(app)
    monkeypatch.setattr(
        leaf, "admin_support_note_corrects",
        lambda message_id, note_id: "leaf-sentinel")
    r = _post(client, tok, mid, ids["third"],
              {"corrects_note_id": str(ids["first"])})
    assert r.status_code == 200
    assert r.get_data(as_text=True) == "leaf-sentinel"
