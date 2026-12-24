"""Support draft version bookkeeping (track OV).

Extracted verbatim from support_draft_parking.py (the
version caps, the monotonic draft stamp, and the discarded
version cap) with no behavior change.
support_draft_parking.py re-exports every moved name so
existing callers are unchanged. Patch
support_draft_versioning for the moved names; this leaf is
their canonical home.
"""

import datetime

from support_draft_display import _now


# Versions kept per operator, thread, and kind (track BL):
# enough for a few tabs, bounded so parking cannot grow the
# table without limit. Oldest versions drop first.
DRAFT_VERSION_CAP = 5
# Discarded versions kept per operator, thread, and kind
# inside the undo window; older discards purge first, so
# park/discard cycles cannot accumulate without limit.
DRAFT_DISCARDED_CAP = 5


def _next_draft_stamp(conn, operator_user_id, message_id, kind):
    """Timestamp strictly newer than the group's newest.

    Ordering is created_at then id, so an undo of an old
    row landing in the same instant as a fresh park could
    lose the tie to the newer id and not be the restored
    version. A monotonic stamp makes the last action the
    newest, deterministically.
    """
    now = _now()
    row = conn.execute(
        "SELECT MAX(created_at) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if row and row[0]:
        try:
            latest = datetime.datetime.fromisoformat(row[0])
        except ValueError:
            latest = None
        if latest is not None and latest >= now:
            now = latest + datetime.timedelta(microseconds=1)
    return now.isoformat()


def _cap_discarded(conn, operator_user_id, message_id, kind):
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NOT NULL"
        "  ORDER BY discarded_at DESC, id DESC LIMIT ?)",
        (operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_DISCARDED_CAP),
    )
