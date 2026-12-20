"""Track NI pins: admin thread list split from support_admin_thread."""

import pickle
import subprocess
import sys

import events
import pilot
import support_admin_list
import support_admin_thread
import support_inbox
import support_routes
from app import create_app


def test_moved_name_reexported_identically():
    assert support_admin_thread.admin_support is (
        support_admin_list.admin_support)
    assert support_inbox.admin_support is (
        support_admin_list.admin_support)
    assert support_routes.admin_support is (
        support_admin_list.admin_support)
    assert pilot.admin_support is support_admin_list.admin_support
    assert support_admin_list.admin_support.__module__ == (
        "support_admin_list")
    # The reply view stays in support_admin_thread.
    assert support_admin_thread.admin_support_reply.__module__ == (
        "support_admin_thread")


def test_leaf_imports_without_thread_or_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_admin_list; "
         "assert 'support_admin_thread' not in sys.modules; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_pickle_by_leaf_path_and_old_path():
    fn = pickle.loads(pickle.dumps(support_admin_list.admin_support))
    assert fn is support_admin_list.admin_support
    old = pickle.loads(b"csupport_admin_thread\nadmin_support\n.")
    assert old is support_admin_list.admin_support


def test_list_route_preserved_and_view_from_leaf(tmp_path):
    app = create_app(str(tmp_path / "ni.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ("/admin/support", ("GET",), "pilot.admin_support") in rules
    assert len(list(app.url_map.iter_rules())) == 110
    assert app.view_functions[
        "pilot.admin_support"].__module__ == "support_admin_list"
    assert app.view_functions[
        "pilot.admin_support_reply"].__module__ == (
            "support_admin_thread")


def test_signed_out_refusal(tmp_path):
    app = create_app(str(tmp_path / "ni.db"))
    client = app.test_client()
    resp = client.get("/admin/support")
    assert resp.status_code in (302, 404)


def test_admin_list_round_trip_and_notes_stay_admin_only(tmp_path):
    db = str(tmp_path / "ni.db")
    app = create_app(db_path=db)
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    resp = client.post(
        "/register",
        data={"username": "tester", "password": "password123"},
        follow_redirects=True)
    assert resp.status_code == 200
    resp = client.post(
        "/support", data={"subject": "Help", "body": "Something broke."})
    assert resp.status_code == 302
    events.main(["set-admin", "--db", db, "--username", "tester"])
    page = client.get("/admin/support").get_data(as_text=True)
    assert "Help" in page
    assert "Something broke." in page
    # An internal note added by the operator shows on the admin
    # list page but never on the user's own support page.
    import sqlite3
    with sqlite3.connect(db) as conn:
        mid = conn.execute(
            "SELECT id FROM support_messages ORDER BY id DESC"
        ).fetchone()[0]
    resp = client.post(
        f"/admin/support/{mid}/note",
        data={"body": "Internal note ni marker."})
    assert resp.status_code == 302
    page = client.get("/admin/support").get_data(as_text=True)
    assert "Internal note ni marker." in page
    user_page = client.get("/support").get_data(as_text=True)
    assert "Internal note ni marker." not in user_page
