"""Track FG pins: admin support inbox split from support_routes.

The admin inbox routes and their helpers moved verbatim into
support_inbox.py. These pins prove the route map is unchanged
(same URLs, methods, pilot.* endpoints, total 110), the views
really come from the new module, support_routes re-exports the
moved names identically, and either module imports first.
"""

import subprocess
import sys

import support_inbox
import support_routes
from app import create_app

ADMIN_ROUTES = {
    ("/admin/support", ("GET",), "pilot.admin_support"),
    ("/admin/support/<int:message_id>/reply", ("POST",),
     "pilot.admin_support_reply"),
    ("/admin/support/<int:message_id>/note", ("POST",),
     "pilot.admin_support_note"),
    ("/admin/support/<int:message_id>/note/<int:note_id>/corrects",
     ("POST",), "pilot.admin_support_note_corrects"),
    ("/admin/support/<int:message_id>/stale-back", ("POST",),
     "pilot.admin_support_stale_back"),
    ("/admin/support/<int:message_id>/draft-discard", ("POST",),
     "pilot.admin_support_draft_discard"),
    ("/admin/support/<int:message_id>/draft-undiscard", ("POST",),
     "pilot.admin_support_draft_undiscard"),
    ("/admin/support/<int:message_id>/draft-restore", ("POST",),
     "pilot.admin_support_draft_restore"),
    ("/admin/support/<int:message_id>/reopen", ("POST",),
     "pilot.admin_support_reopen"),
    ("/admin/support/<int:message_id>/handled", ("POST",),
     "pilot.admin_support_handled"),
    ("/admin/support/source-fallback-reset", ("POST",),
     "pilot.admin_support_source_fallback_reset"),
    ("/admin/support/source-fallback-resets", ("GET",),
     "pilot.admin_support_source_fallback_resets"),
}

MOVED = [
    "_cursor_arg", "_parse_cursor", "_parse_snapshot",
    "_make_snapshot", "_snapshot_arg", "_insert_final_reply",
    "_record_event", "_thread_version", "_stale_warning",
    "_carry_clear_salt", "_admin_back", "admin_support",
    "admin_support_reply", "admin_support_note",
    "admin_support_note_corrects", "admin_support_stale_back",
    "admin_support_draft_discard",
    "admin_support_draft_undiscard",
    "admin_support_draft_restore", "admin_support_reopen",
    "admin_support_handled",
    "admin_support_source_fallback_reset",
    "admin_support_source_fallback_resets",
]


def test_admin_routes_preserved_exactly(tmp_path):
    app = create_app(str(tmp_path / "fg.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert ADMIN_ROUTES <= rules
    assert len(list(app.url_map.iter_rules())) == 110
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert not any(
        name.startswith("support_inbox.") for name in endpoints)


def test_support_rule_order_preserved(tmp_path):
    app = create_app(str(tmp_path / "fg.db"))
    endpoints = [rule.endpoint for rule in app.url_map.iter_rules()
                 if rule.endpoint.startswith("pilot.")
                 and "support" in rule.endpoint]
    assert endpoints == [
        "pilot.support", "pilot.support_follow_up",
        "pilot.admin_support", "pilot.admin_support_reply",
        "pilot.admin_support_note",
        "pilot.admin_support_note_corrects",
        "pilot.admin_support_stale_back",
        "pilot.admin_support_draft_discard",
        "pilot.admin_support_draft_undiscard",
        "pilot.admin_support_draft_restore",
        "pilot.admin_support_reopen",
        "pilot.admin_support_handled",
        "pilot.admin_support_source_fallback_reset",
        "pilot.admin_support_source_fallback_resets",
    ]
    assert "admin_support" in dir(support_routes)


def test_admin_views_come_from_inbox_module(tmp_path):
    app = create_app(str(tmp_path / "fg.db"))
    for _, _, endpoint in ADMIN_ROUTES:
        view = app.view_functions[endpoint]
        # Track GU: draft actions live in support_admin_drafts.
        # Track HH: thread list/reply live in support_admin_thread.
        # Track JC: note actions live in support_admin_notes.
        # Track LT: fallback reset/history live in support_fallback.
        if endpoint in (
                "pilot.admin_support_source_fallback_reset",
                "pilot.admin_support_source_fallback_resets"):
            expected = "support_fallback"
        elif endpoint in (
                "pilot.admin_support_stale_back",
                "pilot.admin_support_draft_discard",
                "pilot.admin_support_draft_undiscard",
                "pilot.admin_support_draft_restore"):
            expected = "support_admin_drafts"
        elif endpoint in (
                "pilot.admin_support_note",
                "pilot.admin_support_note_corrects"):
            expected = "support_admin_notes"
        elif endpoint == "pilot.admin_support":
            # Track NI: the thread list view lives in support_admin_list.
            expected = "support_admin_list"
        elif endpoint == "pilot.admin_support_reply":
            expected = "support_admin_thread"
        else:
            expected = "support_inbox"
        assert view.__module__ == expected, endpoint


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(support_routes, name) is getattr(
            support_inbox, name), name


def test_either_module_imports_first_and_admin_redirects(tmp_path):
    for first in ("support_inbox", "support_routes"):
        proc = subprocess.run(
            [sys.executable, "-c", f"import {first}"],
            capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
    app = create_app(str(tmp_path / "fg.db"))
    client = app.test_client()
    resp = client.get("/admin/support")
    assert resp.status_code in (302, 404)
