"""Track HH pins: admin thread list/reply split from support_inbox."""

import re
import subprocess
import sys

import support_admin_thread
import support_inbox
import support_routes
from app import create_app

MOVED = [
    "admin_support",
    "admin_support_reply",
]

THREAD_ROUTES = {
    ("/admin/support", ("GET",),
     "pilot.admin_support"),
    ("/admin/support/<int:message_id>/reply", ("POST",),
     "pilot.admin_support_reply"),
}


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_inbox, name) is getattr(
            support_admin_thread, name), name
        assert getattr(support_routes, name) is getattr(
            support_admin_thread, name), name


def test_leaf_imports_without_support_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_admin_thread; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_thread_routes_preserved_and_views_from_leaf(tmp_path):
    app = create_app(str(tmp_path / "hh.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert THREAD_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    for _, _, endpoint in THREAD_ROUTES:
        view = app.view_functions[endpoint]
        # Track NI: the thread list view lives in support_admin_list.
        expected = (
            "support_admin_list"
            if endpoint == "pilot.admin_support"
            else "support_admin_thread")
        assert view.__module__ == expected, endpoint


def test_signed_out_refusal(tmp_path):
    app = create_app(str(tmp_path / "hh.db"))
    client = app.test_client()
    resp = client.get("/admin/support")
    assert resp.status_code in (302, 404)
    landing = client.get("/").get_data(as_text=True)
    token = re.search(
        r'name="csrf_token"[^>]*value="([^"]+)"', landing).group(1)
    resp = client.post("/admin/support/1/reply",
                       data={"csrf_token": token, "body": "hi"})
    assert resp.status_code == 404
