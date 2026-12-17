"""Track GU pins: admin draft actions split from support_inbox."""

import re
import subprocess
import sys

import support_admin_drafts
import support_inbox
import support_routes
from app import create_app

MOVED = [
    "_admin_back",
    "admin_support_stale_back",
    "admin_support_draft_discard",
    "admin_support_draft_undiscard",
    "admin_support_draft_restore",
]

DRAFT_ROUTES = {
    ("/admin/support/<int:message_id>/stale-back", ("POST",),
     "pilot.admin_support_stale_back"),
    ("/admin/support/<int:message_id>/draft-discard", ("POST",),
     "pilot.admin_support_draft_discard"),
    ("/admin/support/<int:message_id>/draft-undiscard", ("POST",),
     "pilot.admin_support_draft_undiscard"),
    ("/admin/support/<int:message_id>/draft-restore", ("POST",),
     "pilot.admin_support_draft_restore"),
}


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_inbox, name) is getattr(
            support_admin_drafts, name), name
        assert getattr(support_routes, name) is getattr(
            support_admin_drafts, name), name


def test_leaf_imports_without_support_inbox():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; import support_admin_drafts; "
         "assert 'support_inbox' not in sys.modules"],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_draft_routes_preserved_and_views_from_leaf(tmp_path):
    app = create_app(str(tmp_path / "gu.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert DRAFT_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    for _, _, endpoint in DRAFT_ROUTES:
        view = app.view_functions[endpoint]
        assert view.__module__ == "support_admin_drafts", endpoint


def test_admin_back_round_trip_and_signed_out_refusal(tmp_path):
    app = create_app(str(tmp_path / "gu.db"))
    with app.test_request_context("/admin/support?cursor=bogus"):
        resp = support_admin_drafts._admin_back(done="draft_discarded")
    assert resp.status_code == 302
    assert "done=draft_discarded" in resp.headers["Location"]
    client = app.test_client()
    landing = client.get("/").get_data(as_text=True)
    token = re.search(
        r'name="csrf_token"[^>]*value="([^"]+)"', landing).group(1)
    for path in ("/admin/support/1/stale-back",
                 "/admin/support/1/draft-discard",
                 "/admin/support/1/draft-undiscard",
                 "/admin/support/1/draft-restore"):
        resp = client.post(path, data={"csrf_token": token})
        assert resp.status_code == 404, path
