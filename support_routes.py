"""Support routes module (track EL).

Extracted verbatim from pilot.py (the in-product support route
group: user support thread, admin support inbox, drafts, notes,
fallback resets) with no behavior change: same URLs, methods, and
endpoint names (pilot.support, pilot.admin_support, and friends).
The only mechanical edits are route decorators replaced by the
explicit register() table at the bottom.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint endpoints
with the blueprint name and these routes predate the extraction:
their pilot.* endpoint names are part of the app route map
identity, pinned by tests/test_support_blueprint_el.py. There is
deliberately no Blueprint object here: the register() table is the
sole route definition, so nothing can drift or double-register.
pilot.py re-exports the moved names so existing callers are
unchanged. The user thread views moved to
support_user_routes.py (track HW) and are re-exported here
lazily, identically. Shared thread helpers moved to
support_helpers.py (track IK) and are re-exported here
identically. The support schema and _connect moved to
support_schema.py (track JN) and are re-exported here
identically. Registration order note: the support rules now register
after the remaining pilot rules instead of interleaved; no support
pattern overlaps a remaining pilot pattern (distinct literals and
int converters), so matching precedence is unchanged.
"""

import datetime
import functools

from flask import (
    abort,
    current_app,
    redirect,
    request,
    session,
    url_for,
)

import store
import support_drafts
import support_notes

# Track EO draft split: draft parking/restore lives in
# support_drafts.py; re-exported here so every existing
# caller is unchanged.
MAX_BODY = support_drafts.MAX_BODY
_SECRET_PATTERNS = support_drafts._SECRET_PATTERNS
redact_secrets = support_drafts.redact_secrets
_now = support_drafts._now
DRAFT_MAX_AGE_DAYS = support_drafts.DRAFT_MAX_AGE_DAYS
DRAFT_VERSION_CAP = support_drafts.DRAFT_VERSION_CAP
DRAFT_UNDO_MINUTES = support_drafts.DRAFT_UNDO_MINUTES
DRAFT_DISCARDED_CAP = support_drafts.DRAFT_DISCARDED_CAP
DRAFT_PREVIEW_CHARS = support_drafts.DRAFT_PREVIEW_CHARS
DRAFT_PREVIEW_LINES = support_drafts.DRAFT_PREVIEW_LINES
DRAFT_LABEL_PREVIEW_CHARS = support_drafts.DRAFT_LABEL_PREVIEW_CHARS
_next_draft_stamp = support_drafts._next_draft_stamp
_cap_discarded = support_drafts._cap_discarded
_save_draft = support_drafts._save_draft
_discard_draft = support_drafts._discard_draft
_undiscard_draft = support_drafts._undiscard_draft
_clear_draft = support_drafts._clear_draft
_draft_versions_left = support_drafts._draft_versions_left
_park_displaced = support_drafts._park_displaced
MAX_EXTRA_CARRY = support_drafts.MAX_EXTRA_CARRY
DRAFT_SOURCES = support_drafts.DRAFT_SOURCES
DRAFT_SOURCE_CODES = support_drafts.DRAFT_SOURCE_CODES
_count_source_fallback = support_drafts._count_source_fallback
_park_both_kinds = support_drafts._park_both_kinds
_form_draft_id = support_drafts._form_draft_id
_draft_preview = support_drafts._draft_preview
_draft_label_preview = support_drafts._draft_label_preview
_draft_label_time = support_drafts._draft_label_time
_flash_restore_focus = support_drafts._flash_restore_focus
_pop_restore_focus = support_drafts._pop_restore_focus
_annotate_draft = support_drafts._annotate_draft
_operator_drafts = support_drafts._operator_drafts
_discarded_drafts = support_drafts._discarded_drafts

# Track EQ notes split: operator notes and reset history
# live in support_notes.py; re-exported here so every
# existing caller is unchanged.
_notes = support_notes._notes
_annotate_notes = support_notes._annotate_notes
_admin_timezone = support_notes._admin_timezone
_reset_entry = support_notes._reset_entry
_source_fallback_stats = support_notes._source_fallback_stats

MAX_SUPPORT_PER_HOUR = 5
MAX_SUBJECT = 120
USER_PAGE_SIZE = 10
MAX_THREAD_NOTES = support_notes.MAX_THREAD_NOTES

# Track IK helpers split: shared thread helpers and their
# constants live in support_helpers.py; re-exported here so
# every existing caller is unchanged. Patch support_helpers
# for the moved names.
from support_helpers import (  # noqa: F401
    ADMIN_PAGE_SIZE,
    MAX_THREAD_REPLIES,
    _INJECTION_SHAPED,
    _cursor_sig,
    _events,
    _flag_injection_shaped,
    _insert_reply_capped,
    _page_args,
    _recent_support_writes,
    _snapshot_sig,
    _threads,
)

# Pilot success bar from the plan verdict: same contract on 3 or more


def _db():
    return current_app.config["DB_PATH"]


# Track JN schema split: support tables and migrations live in
# support_schema.py; re-exported here so every existing
# caller is unchanged. Patch support_schema for moved names.
from support_schema import (  # noqa: F401
    _canonical_connect,
    _connect,
)


def _login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.method == "GET":
                return redirect(
                    url_for("login", next=request.full_path.rstrip("?"))
                )
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def _admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = store.get_user_by_id(_db(), session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        return view(*args, **kwargs)

    return wrapped



def purge_expired_drafts(db_path, now=None):
    """Delete expired drafts of every operator (track BQ).

    Live versions past DRAFT_MAX_AGE_DAYS and discarded
    versions past the undo window. Run daily by the
    scheduler so rows do not linger until the next admin
    page load. Returns how many rows were deleted; callers
    log the count only, never draft text.
    """
    now = now or _now()
    live_cutoff = (now - datetime.timedelta(
        days=DRAFT_MAX_AGE_DAYS)).isoformat()
    undo_cutoff = (now - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM support_drafts WHERE"
            " (discarded_at IS NULL AND created_at < ?)"
            " OR (discarded_at IS NOT NULL"
            "     AND discarded_at < ?)",
            (live_cutoff, undo_cutoff))
        conn.commit()
        return cur.rowcount



RESET_HISTORY_PAGE_SIZE = (
    support_notes.RESET_HISTORY_PAGE_SIZE)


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
# imported first: support_inbox imports shared helpers from here,
# so a top-level import of it here would be a cycle.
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


def __getattr__(name):
    if name in _USER_NAMES:
        import support_user_routes

        return getattr(support_user_routes, name)
    if name in _INBOX_NAMES:
        import support_inbox

        return getattr(support_inbox, name)
    raise AttributeError(
        f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | _INBOX_NAMES | _USER_NAMES)
