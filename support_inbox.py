"""Admin support inbox routes (track FG).

Split verbatim from support_routes.py (the admin inbox: thread
list, replies, notes, draft parking actions, reopen/handled,
source fallback resets) with no behavior change: same URLs,
methods, and pilot.* endpoint names, registered through the
explicit register_admin() table below with bare endpoint names.

Shared support helpers (connection, auth decorators, draft and
note machinery) stay in support_routes.py and are imported from
there; support_routes re-exports the moved names lazily so every
existing caller is unchanged and either module can be imported
first without a cycle. The draft actions and the back-to-inbox
helper moved to support_admin_drafts.py (track GU) and are
re-exported here identically. The thread list page and the
operator reply action moved to support_admin_thread.py
(track HH) and are re-exported here identically. The
internal note actions moved to support_admin_notes.py
(track JC) and are re-exported here identically. The
source fallback counter reset and history moved to
support_fallback.py (track LT) and are re-exported here
identically.
"""

from flask import (
    request,
    session,
)

import store
from support_inbox_core import (  # noqa: F401  (some re-exported)
    _carry_clear_salt,
    _cursor_arg,
    _insert_final_reply,
    _make_snapshot,
    _parse_cursor,
    _parse_snapshot,
    _record_event,
    _snapshot_arg,
    _stale_warning,
    _thread_version,
)
from support_routes import (
    _admin_required,
    _connect,
    _db,
    _now,
)
from support_admin_thread import (  # noqa: F401  (re-exported)
    admin_support,
    admin_support_reply,
)
from support_admin_notes import (  # noqa: F401  (re-exported)
    admin_support_note,
    admin_support_note_corrects,
)
from support_admin_drafts import (  # noqa: F401  (re-exported)
    _admin_back,
    admin_support_draft_discard,
    admin_support_draft_restore,
    admin_support_draft_undiscard,
    admin_support_stale_back,
)
from support_fallback import (  # noqa: F401  (re-exported)
    admin_support_source_fallback_reset,
    admin_support_source_fallback_resets,
)





@_admin_required
def admin_support_reopen(message_id):
    """Undo a final close (track BH).

    Clears the closed state and the final flag so the user
    can follow up and a second final reply can close the
    thread again. Close and reopen events stay in the admin
    history; the audit log records who reopened.
    """
    operator = store.get_user_by_id(_db(), session.get("user_id"))
    with _connect(_db()) as conn:
        cur = conn.execute(
            "UPDATE support_messages"
            " SET closed_at=NULL, handled_at=NULL"
            " WHERE id=? AND closed_at IS NOT NULL",
            (message_id,),
        )
        if cur.rowcount != 1:
            return _admin_back(not_closed=1)
        conn.execute(
            "UPDATE support_replies SET final=0, was_final=1"
            " WHERE message_id=? AND final=1",
            (message_id,),
        )
        reason = request.form.get("reason", "").strip()[:200]
        _record_event(
            conn, message_id, "reopened",
            operator["username"] if operator else None,
            detail=reason or None)
        store._audit(
            conn, "support_thread_reopened",
            "Support conversation reopened after final reply",
            actor_user_id=session.get("user_id"),
            message_id=message_id,
        )
        conn.commit()
    return _admin_back(done="reopened")

@_admin_required
def admin_support_handled(message_id):
    with _connect(_db()) as conn:
        conn.execute(
            "UPDATE support_messages SET handled_at=?"
            " WHERE id=? AND handled_at IS NULL",
            (_now().isoformat(), message_id),
        )
        conn.commit()
    return _admin_back(done="handled")



def register_admin(app):
    """Add the admin inbox routes with their original pilot.* names."""
    app.add_url_rule("/admin/support", "pilot.admin_support",
                     admin_support)
    app.add_url_rule("/admin/support/<int:message_id>/reply",
                     "pilot.admin_support_reply",
                     admin_support_reply, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/note",
                     "pilot.admin_support_note",
                     admin_support_note, methods=["POST"])
    app.add_url_rule(
        "/admin/support/<int:message_id>/note/<int:note_id>/corrects",
        "pilot.admin_support_note_corrects",
        admin_support_note_corrects, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/stale-back",
                     "pilot.admin_support_stale_back",
                     admin_support_stale_back, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/draft-discard",
                     "pilot.admin_support_draft_discard",
                     admin_support_draft_discard, methods=["POST"])
    app.add_url_rule(
        "/admin/support/<int:message_id>/draft-undiscard",
        "pilot.admin_support_draft_undiscard",
        admin_support_draft_undiscard, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/draft-restore",
                     "pilot.admin_support_draft_restore",
                     admin_support_draft_restore, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/reopen",
                     "pilot.admin_support_reopen",
                     admin_support_reopen, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/handled",
                     "pilot.admin_support_handled",
                     admin_support_handled, methods=["POST"])
    app.add_url_rule("/admin/support/source-fallback-reset",
                     "pilot.admin_support_source_fallback_reset",
                     admin_support_source_fallback_reset,
                     methods=["POST"])
    app.add_url_rule("/admin/support/source-fallback-resets",
                     "pilot.admin_support_source_fallback_resets",
                     admin_support_source_fallback_resets)
