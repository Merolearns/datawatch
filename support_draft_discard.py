"""Support draft discard and undo storage (track PZ).

Extracted from support_draft_parking.py (the discard and
undo pair) with no behavior change. support_draft_parking
re-exports both names, and support_drafts re-exports them
onward, so existing callers are unchanged.

Patch seam note: the two functions resolve every
collaborator they use (_cap_discarded, _next_draft_stamp,
_now, DRAFT_UNDO_MINUTES, DRAFT_VERSION_CAP) through the
support_draft_parking module object at call time, so
patching any of those names on support_draft_parking
intercepts discard and undo calls exactly as before the
move, when the bodies were resident there. Patch
support_draft_discard for the discard and undo bodies
themselves.
"""

import datetime


def _discard_draft(conn, operator_user_id, message_id, kind,
                   draft_id=None):
    """Discard one live version, recoverably (track BM).

    The row is marked discarded instead of deleted, so the
    operator can undo from the admin page for
    DRAFT_UNDO_MINUTES; after that it is purged. Discard
    names its version; a pre-versioning form names only the
    thread and kind, so the newest live version goes.
    Returns True when a version was discarded.
    """
    if draft_id is not None:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (_parking._now().isoformat(), draft_id, operator_user_id,
             message_id, kind),
        )
    else:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id = (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (_parking._now().isoformat(), operator_user_id,
             message_id, kind),
        )
    if cur.rowcount == 1:
        _parking._cap_discarded(conn, operator_user_id,
                                message_id, kind)
        return True
    return False


def _undiscard_draft(conn, operator_user_id, message_id, kind,
                     draft_id):
    """Undo a discard inside the window (track BM).

    The version comes back live with a refreshed timestamp,
    so it is the one restored into the form and its expiry
    restarts. The cap still holds: versions past it drop
    oldest first. Returns (restored, evicted, expired); a
    version past the undo window is deleted and reported
    expired, so the operator hears which happened.
    """
    if draft_id is None:
        return False, 0, False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT discarded_at FROM support_drafts"
        " WHERE id=? AND operator_user_id=?"
        " AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL",
        (draft_id, operator_user_id, message_id, kind),
    ).fetchone()
    if row is None:
        return False, 0, False
    cutoff = (_parking._now() - datetime.timedelta(
        minutes=_parking.DRAFT_UNDO_MINUTES)).isoformat()
    if row["discarded_at"] < cutoff:
        conn.execute(
            "DELETE FROM support_drafts WHERE id=?", (draft_id,))
        return False, 0, True
    cur = conn.execute(
        "UPDATE support_drafts"
        " SET discarded_at=NULL, created_at=?"
        " WHERE id=? AND discarded_at IS NOT NULL"
        " AND discarded_at >= ?",
        (_parking._next_draft_stamp(conn, operator_user_id,
                                    message_id, kind),
         draft_id, cutoff),
    )
    if cur.rowcount != 1:
        return False, 0, True
    # Evicted versions are not deleted outright: they move
    # to the discarded state, so the operator can undo the
    # eviction inside the same window as a discard.
    cur = conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL"
        "  ORDER BY created_at DESC, id DESC LIMIT ?)",
        (_parking._now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         _parking.DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _parking._cap_discarded(conn, operator_user_id,
                                message_id, kind)
    return True, evicted, False


# Imported last, on purpose: support_draft_parking imports
# this leaf for its re-exports, so the parking module may
# still be initializing when this line runs. The functions
# above only dereference _parking at call time, by which
# point the module is fully loaded. Do not move this import
# to the top and do not let an import sorter reorder it.
import support_draft_parking as _parking  # noqa: E402,F401
