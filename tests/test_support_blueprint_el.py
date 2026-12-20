"""Track EL pins: support routes live in their own module, unchanged.

Before the extraction the support route group (user thread, admin
inbox, drafts, notes, fallback resets) sat inside pilot.py. These
pins prove the move to support_routes.py preserved the route map
exactly: same URLs, methods, and pilot.* endpoint names, same total
rule count as the pre-extraction baseline (110), the views really
come from the new module, and pilot re-exports the moved names so
existing callers are unchanged.
"""

import pilot
import support_routes
from app import create_app

SUPPORT_ROUTES = {
    ("/support", ("GET", "POST"), "pilot.support"),
    ("/support/<int:message_id>/follow-up", ("POST",),
     "pilot.support_follow_up"),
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


def _rules(app):
    return {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }


def test_support_routes_preserved_exactly(tmp_path):
    app = create_app(str(tmp_path / "el.db"))
    assert SUPPORT_ROUTES <= _rules(app)


def test_no_support_routes_prefix_endpoints(tmp_path):
    app = create_app(str(tmp_path / "el.db"))
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert not any(
        name.startswith("support_routes.") for name in endpoints)
    assert {name for _, _, name in SUPPORT_ROUTES} <= endpoints


def test_route_map_total_matches_baseline(tmp_path):
    app = create_app(str(tmp_path / "el.db"))
    assert len(list(app.url_map.iter_rules())) == 110


def test_support_views_come_from_new_module(tmp_path):
    app = create_app(str(tmp_path / "el.db"))
    for _, _, endpoint in SUPPORT_ROUTES:
        view = app.view_functions[endpoint]
        # Track FG: admin inbox views live in support_inbox.
        # Track GU: draft actions live in support_admin_drafts.
        # Track HH: thread list/reply live in support_admin_thread.
        # Track JC: note actions live in support_admin_notes.
        # Track HW: user thread views live in support_user_routes.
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
        elif endpoint.startswith("pilot.admin_"):
            expected = "support_inbox"
        else:
            expected = "support_user_routes"
        assert view.__module__ == expected, endpoint
    assert pilot._connect is support_routes._connect
    assert pilot.redact_secrets is support_routes.redact_secrets
    assert pilot.purge_expired_drafts is (
        support_routes.purge_expired_drafts)
    assert pilot.MAX_SUPPORT_PER_HOUR == (
        support_routes.MAX_SUPPORT_PER_HOUR)
