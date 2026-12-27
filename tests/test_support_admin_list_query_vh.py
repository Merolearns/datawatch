"""Track VH pins: the snapshot-pinned page query of the
admin support thread list lives in support_admin_list_query.

The query was extracted verbatim from
support_admin_list.admin_support (track NI view): the
snapshot pins the message and reply id ceilings and the
moment handled state is judged at, the cursor walks the
pinned ordering, and the page rows load with their replies,
notes, events, thread versions, the operator's drafts, and
the source fallback stats. Every collaborator resolves
through the support_admin_list module object at call time,
so patching a name on support_admin_list governs the leaf
body exactly as it governed the inline original; patching
the leaf's _load_page name does not rebind the binding the
view imported.
"""

import dis
import pickle
import sqlite3
import subprocess
import sys
import datetime

import pytest

import support_admin_list
import support_admin_list_query
from support_admin_list_query import _load_page


def test_load_page_identity_and_module_home():
    assert support_admin_list._load_page is _load_page
    assert _load_page.__module__ == "support_admin_list_query"
    assert support_admin_list.admin_support.__module__ == \
        "support_admin_list"


def test_view_identity_through_thread_reexport():
    import support_admin_thread
    assert support_admin_thread.admin_support is \
        support_admin_list.admin_support


def test_leaf_globals_are_exactly_the_module_object():
    names = {i.argval for i in dis.get_instructions(_load_page)
             if i.opname in ("LOAD_GLOBAL", "LOAD_NAME")}
    assert names == {
        "_support_admin_list_module", "bool", "dict", "len"}


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_admin_list_query\n"
        "assert 'support_admin_list' in sys.modules\n"
        "assert 'app' not in sys.modules\n"
        "assert 'pilot' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_both_import_orders_subprocess():
    for code in (
            "import support_admin_list_query\n"
            "import support_admin_list\n",
            "import support_admin_list\n"
            "import support_admin_list_query\n"):
        subprocess.run([sys.executable, "-c", code], check=True)


def test_pickle_by_leaf_path_protocol_2():
    restored = pickle.loads(pickle.dumps(_load_page, protocol=2))
    assert restored is _load_page


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "vh-pin-secret")
    import auth
    import store
    from app import create_app
    db_path = str(tmp_path / "vh.db")
    app = create_app(db_path)
    store.init_db(db_path)
    password = "vh-pin-password"
    admin_id = store.create_user(
        db_path, "vh-admin", auth.hash_password(password))
    user_id = store.create_user(
        db_path, "vh-user", auth.hash_password(password))
    now = datetime.datetime.now(datetime.timezone.utc)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET is_admin=1 WHERE id=?", (admin_id,))
        for i in range(30):
            created = (now - datetime.timedelta(
                minutes=30 - i)).isoformat()
            cur = conn.execute(
                "INSERT INTO support_messages"
                " (user_id, subject, body, created_at)"
                " VALUES (?, ?, ?, ?)",
                (user_id, "Thread %02d" % i,
                 "Body %02d." % i, created))
            if i % 3 == 0:
                conn.execute(
                    "INSERT INTO support_replies"
                    " (message_id, author, body, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (cur.lastrowid, "operator",
                     "Reply %02d." % i, created))
            if i % 5 == 0:
                conn.execute(
                    "UPDATE support_messages SET handled_at=?"
                    " WHERE id=?", (created, cur.lastrowid))
        conn.commit()
    return app, db_path, admin_id


def test_load_page_round_trip(seeded):
    app, db_path, admin_id = seeded
    with app.test_request_context("/admin/support"):
        (cursor, snap, snap_invalid, epoch, total, unhandled,
         newer, rows, has_next, replies, notes, events, versions,
         drafts, discarded, fb_total, fb_last, fb_reset_at,
         fb_reset_total, fb_history) = _load_page("", "", admin_id)
        assert snap_invalid is False
        assert cursor is None
        assert total == 30
        assert unhandled == 24
        assert newer == 0
        assert len(rows) == 25
        assert has_next is True
        assert set(replies) == {m["id"] for m in rows}
        assert set(versions) == {m["id"] for m in rows}
        # Page two through the pinned snapshot and cursor.
        last = rows[-1]
        cursor_text = support_admin_list._cursor_arg((
            last["handled_flag"], last["activity"], last["id"]))
        snap_text = support_admin_list._snapshot_arg(snap)
        (cursor2, snap2, invalid2, epoch2, total2, unhandled2,
         newer2, rows2, has_next2, *_rest) = _load_page(
            cursor_text, snap_text, admin_id)
        assert invalid2 is False
        assert snap2 == snap
        assert epoch2 == epoch
        assert total2 == 30
        assert len(rows2) == 5
        assert has_next2 is False
        assert not {m["id"] for m in rows} & {
            m["id"] for m in rows2}


def test_load_page_invalid_snapshot(seeded):
    app, db_path, admin_id = seeded
    with app.test_request_context("/admin/support"):
        result = _load_page("", "not-a-snapshot", admin_id)
        assert result[2] is True
        assert result[7]  # rows still load under a fresh snapshot
        assert result[4] == 30


def test_collaborator_patch_governs_leaf(seeded, monkeypatch):
    app, db_path, admin_id = seeded
    seen = {}
    real_threads = support_admin_list._threads

    def fake_threads(conn, ids):
        seen["ids"] = list(ids)
        return real_threads(conn, ids)

    monkeypatch.setattr(
        support_admin_list, "_threads", fake_threads)
    with app.test_request_context("/admin/support"):
        result = _load_page("", "", admin_id)
    assert seen["ids"] == [m["id"] for m in result[7]]


def test_leaf_rebind_does_not_govern(monkeypatch):
    def fake_load_page(*args):
        raise AssertionError("leaf rebind must not reach the view")

    monkeypatch.setattr(
        support_admin_list_query, "_load_page", fake_load_page)
    assert support_admin_list._load_page is _load_page


def test_resident_binding_is_the_view_seam(seeded, monkeypatch):
    def fake_load_page(*args):
        raise AssertionError("view must call the resident binding")

    monkeypatch.setattr(
        support_admin_list, "_load_page", fake_load_page)
    view = support_admin_list.admin_support.__wrapped__
    assert view.__globals__["_load_page"] is fake_load_page
    assert support_admin_list_query._load_page is _load_page


def test_route_map_unchanged(seeded):
    app, db_path, admin_id = seeded
    rules = {(r.rule, m, r.endpoint)
             for r in app.url_map.iter_rules()
             for m in r.methods}
    assert len(list(app.url_map.iter_rules())) == 110
    assert ("/admin/support", "GET", "pilot.admin_support") in rules
