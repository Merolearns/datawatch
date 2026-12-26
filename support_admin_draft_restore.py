"""Admin support draft restore action (track SZ).

Split verbatim from support_admin_drafts.py (the restore an
older draft version view body) with no behavior change: same
URL, method, and pilot.* endpoint name. The body stays
undecorated here; support_admin_drafts keeps a thin
_admin_required wrapper under the original name delegating
to this body, because the route pins hold the registered
view's module on support_admin_drafts and the admin check
must wrap the registered view exactly as before. _admin_back
stays in support_admin_drafts (the sibling admin modules
import it from there), so this leaf binds it from the
resident at the bottom of the module, after the function
definition; the resident imports this leaf only after
_admin_back is defined, so both import orders load cleanly.
Patch this module for the restore body; patch
support_admin_drafts for the wrapper and for _admin_back.
Never register this function directly: the admin check
lives on the resident wrapper, and the route pins hold the
registered view's module on support_admin_drafts. The body
resolves _admin_back and its collaborators through this
module's own bindings, so patching those names on
support_admin_drafts does not reach it (zero existing patch
sites on any of them, grep-verified); patch this module,
or support_routes for the shared collaborators, instead.
The moved function pickles under this module's path, which
did not exist before the split; the registered view keeps
the support_admin_drafts path through the wrapper, and no
persisted function pickles are known in the app.
"""

from flask import request, session

from support_routes import (
    DRAFT_VERSION_CAP,
    _cap_discarded,
    _connect,
    _db,
    _flash_restore_focus,
    _form_draft_id,
    _next_draft_stamp,
    _now,
    _park_both_kinds,
)


def admin_support_draft_restore(message_id):
    """Restore an older draft version (track BL).

    Picking a version makes it the newest, so it is the one
    restored into the form; the version it replaced stays
    listed as an older version, nothing is overwritten.
    """
    kind = request.form.get("kind", "reply")
    if kind not in ("reply", "note"):
        kind = "reply"
    draft_id = _form_draft_id()
    displaced = None
    already = None
    evicted = 0
    extra_parked = 0
    if draft_id is not None:
        with _connect(_db()) as conn:
            live = conn.execute(
                "SELECT id, body FROM support_drafts"
                " WHERE id=? AND operator_user_id=?"
                " AND message_id=? AND kind=?"
                " AND discarded_at IS NULL",
                (draft_id, session.get("user_id"),
                 message_id, kind)).fetchone()
            if live is None:
                return _admin_back(done="draft_undo_gone")
            (displaced, already, evicted,
             extra_parked) = _park_both_kinds(
                conn, session.get("user_id"), message_id, kind)
            # Parking may have evicted the target itself when
            # the cap was full; the version the operator
            # picked still wins and becomes the newest.
            conn.execute(
                "UPDATE support_drafts"
                " SET discarded_at=NULL, created_at=?"
                " WHERE id=? AND operator_user_id=?"
                " AND message_id=? AND kind=?",
                (_next_draft_stamp(
                    conn, session.get("user_id"),
                    message_id, kind),
                 draft_id, session.get("user_id"),
                 message_id, kind),
            )
            # Reviving an evicted target can leave cap+1 live
            # versions; drop the oldest other version into
            # the undoable discarded state so the cap holds.
            cur = conn.execute(
                "UPDATE support_drafts SET discarded_at=?"
                " WHERE operator_user_id=? AND message_id=?"
                " AND kind=? AND discarded_at IS NULL"
                " AND id != ?"
                " AND id NOT IN (SELECT id FROM support_drafts"
                "  WHERE operator_user_id=? AND message_id=?"
                "  AND kind=? AND discarded_at IS NULL"
                "  AND id != ?"
                "  ORDER BY created_at DESC, id DESC LIMIT ?)",
                (_now().isoformat(), session.get("user_id"),
                 message_id, kind, draft_id,
                 session.get("user_id"), message_id, kind,
                 draft_id, DRAFT_VERSION_CAP - 1),
            )
            if cur.rowcount:
                evicted += cur.rowcount
                _cap_discarded(
                    conn, session.get("user_id"),
                    message_id, kind)
            conn.commit()
            focus_nonce = _flash_restore_focus(
                message_id, kind, draft_id, live["body"])
    return _admin_back(
        done="draft_restored",
        focus_nonce=locals().get("focus_nonce"),
        draft_evicted=1 if evicted else None,
        draft_displaced=displaced, draft_kept=already,
        draft_extra=extra_parked or None)


# Bound last, after the function definition above:
# support_admin_drafts imports this module only after its own
# _admin_back is defined, and importing this module first
# loads the resident in full before this line runs, so the
# name is always available here. Do not move this import
# above the function definition.
from support_admin_drafts import _admin_back  # noqa: E402
