"""Admin support source fallback counter routes (track LT).

Split verbatim from support_inbox.py (the draft source
fallback counter reset action and the paginated reset
history page) with no behavior change: same URLs, methods,
and pilot.* endpoint names, registered through
support_inbox.register_admin().

Shared support helpers stay in support_routes.py and
support_admin_drafts.py and are imported from there;
support_inbox re-exports the moved names identically so
every existing caller is unchanged. Patch support_fallback
for the moved views.

The reset history page body moved to
support_fallback_history (track VK): the view below is a
thin _admin_required wrapper under the original name,
signature, and docstring delegating through that module
object, because existing pins hold the registered view's
module home on support_fallback. The flask and
support_routes names only the page body still uses are
kept imported here with noqa markers: the leaf reads them
through this module's namespace, so patching them here
governs the leaf body exactly as before. Patch
support_fallback_history for the page body.
"""

from flask import (
    render_template,  # noqa: F401  (read by support_fallback_history through this module)
    request,  # noqa: F401  (read by support_fallback_history through this module)
    session,
)

import store
import support_fallback_history
from support_admin_drafts import _admin_back
from support_routes import (
    RESET_HISTORY_PAGE_SIZE,  # noqa: F401  (read by the leaf through this module)
    _admin_required,
    _admin_timezone,  # noqa: F401  (read by the leaf through this module)
    _connect,
    _db,
    _reset_entry,  # noqa: F401  (read by the leaf through this module)
)


@_admin_required
def admin_support_source_fallback_reset():
    """Reset the draft source fallback counter (track CH).

    The counter only ever rises, so once the operator has
    seen it and fixed whatever sent unknown source codes,
    resetting makes a fresh rise visible again instead of
    hiding in the old total. The audit entry records who
    reset it and the count it cleared, never any text or
    submitted code (none is stored).
    """
    with _connect(_db()) as conn:
        # One immediate transaction: capture, zero, and
        # audit together, so a concurrent increment or
        # reset cannot be lost or double-recorded. An
        # already-zero counter is a no-op with no audit
        # entry, so repeated posts cannot flood the log.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT total, last_at FROM"
            " support_source_fallback_counter WHERE id=1"
        ).fetchone()
        total = row[0] if row else 0
        if total:
            conn.execute(
                "UPDATE support_source_fallback_counter"
                " SET total = 0, last_at = NULL"
                " WHERE id = 1")
            store._audit(
                conn, "support_source_fallback_reset",
                "Draft source fallback counter reset",
                actor_user_id=session.get("user_id"),
                previous_total=total,
                previous_last_at=row[1],
            )
        conn.commit()
    return _admin_back(done="source_fallback_reset")


@_admin_required
def admin_support_source_fallback_resets():
    """Every fallback counter reset, paginated (track CO).

    The support page shows only the latest five; older
    resets lived only in the audit log. This page lists
    them all, newest first, aggregate only: time, who
    reset it, and the count it cleared, never any text
    or submitted code (none is stored). Pages walk by
    audit id, so a reset landing mid-browse cannot shift
    entries between pages.
    """
    return support_fallback_history.fallback_resets_page()
