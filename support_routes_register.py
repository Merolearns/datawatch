"""Support route registration and lazy names (track VC).

Split from support_routes.py: the register() table that adds
the user support routes and hands off to the admin inbox
registration, plus the lazy re-export surface (the inbox and
user name sets and the resolver behind the support_routes
module __getattr__). No behavior change: same URLs, methods,
endpoint names, and registration order, and the same lazy
attribute results and error text.

Module __getattr__ and __dir__ only take effect when defined
on the module itself (PEP 562), so support_routes keeps thin
__getattr__ and __dir__ definitions that delegate here; the
name sets, the resolver logic, the directory computation, and
register live here. Patch support_routes_register for the
moved bodies and name sets; patching a name on support_routes
replaces only its re-export binding, while patching
support_routes_register.register governs the registration
support_routes.register performs, because that binding is the
leaf function itself. The resolver reads the name sets through
this module's globals, so patching them here governs the
support_routes lazy surface as well.
"""


def register(app):
    """Add the support routes with their original pilot.* names."""
    import support_user_routes

    app.add_url_rule("/support", "pilot.support",
                     support_user_routes.support,
                     methods=["GET", "POST"])
    app.add_url_rule("/support/<int:message_id>/follow-up",
                     "pilot.support_follow_up",
                     support_user_routes.support_follow_up,
                     methods=["POST"])
    import support_inbox

    support_inbox.register_admin(app)


# Track FG inbox split: admin inbox routes and their helpers live
# in support_inbox.py. Re-exported lazily (module __getattr__) so
# existing callers are unchanged and either module can be
# imported first: support_inbox imports shared helpers from
# support_routes, so a top-level import of it there would be a
# cycle.
_INBOX_NAMES = frozenset({
    "_cursor_arg",
    "_parse_cursor",
    "_parse_snapshot",
    "_make_snapshot",
    "_snapshot_arg",
    "_insert_final_reply",
    "_record_event",
    "_thread_version",
    "_stale_warning",
    "_carry_clear_salt",
    "_admin_back",
    "admin_support",
    "admin_support_reply",
    "admin_support_note",
    "admin_support_note_corrects",
    "admin_support_stale_back",
    "admin_support_draft_discard",
    "admin_support_draft_undiscard",
    "admin_support_draft_restore",
    "admin_support_reopen",
    "admin_support_handled",
    "admin_support_source_fallback_reset",
    "admin_support_source_fallback_resets",
})


_USER_NAMES = frozenset({"support", "support_follow_up"})


def lazy_attr(name, module_name):
    """Resolve one lazy support_routes attribute by name."""
    if name in _USER_NAMES:
        import support_user_routes

        return getattr(support_user_routes, name)
    if name in _INBOX_NAMES:
        import support_inbox

        return getattr(support_inbox, name)
    raise AttributeError(
        f"module {module_name!r} has no attribute {name!r}")


def lazy_dir(module_globals):
    """Compute the support_routes directory listing."""
    return sorted(set(module_globals) | _INBOX_NAMES | _USER_NAMES)
