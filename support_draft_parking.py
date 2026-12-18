"""Support draft parking storage (track JB).

Extracted verbatim from support_drafts.py (secret redaction,
draft version caps, park/discard/undo/clear storage) with
no behavior change. support_drafts.py re-exports every
moved name so existing callers are unchanged. Patch
support_draft_parking for the moved names.
"""

import datetime
import re

from support_draft_display import DRAFT_UNDO_MINUTES, _now


MAX_BODY = 4000


_SECRET_PATTERNS = (
    # Share links are bearer credentials; API keys and tokens too.
    re.compile(r"/share/[A-Za-z0-9_-]{16,}(?:[?#][^\s]*)?"),
    re.compile(r"\b(?:sk|api|key|token)[-_][A-Za-z0-9_-]{12,}\b", re.I),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
)

def redact_secrets(text):
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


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


def _save_draft(conn, operator_user_id, message_id, kind, body,
                final=False, corrects_note_id=None, source=None):
    """Park one draft version atomically (tracks BL, BM).

    Parking text that differs from the newest live version
    keeps both, so two tabs no longer overwrite each other.
    Re-parking identical text only refreshes its timestamp.
    Versions past the cap drop oldest first. The compare,
    insert, and cap eviction run in one BEGIN IMMEDIATE
    transaction, so simultaneous parks from two tabs cannot
    both pass the compare (duplicating identical text) or
    both insert past the cap. Returns how many oldest
    versions the cap evicted, so the caller can say so.
    The caller still commits.
    """
    body = redact_secrets(body)
    final_flag = 1 if final else 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE discarded_at IS NOT NULL AND discarded_at < ?",
        ((_now() - datetime.timedelta(
            minutes=DRAFT_UNDO_MINUTES)).isoformat(),))
    newest = conn.execute(
        "SELECT id, body, final, corrects_note_id, source"
        " FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if newest is not None and newest["body"] == body \
            and newest["final"] == final_flag \
            and newest["corrects_note_id"] == corrects_note_id:
        # A rescued copy of the newest text still records
        # where it was rescued from, once (track CD). A
        # main-box re-park never relabels a legacy version
        # that has no recorded source (track CG): its
        # origin stays honestly unrecorded.
        conn.execute(
            "UPDATE support_drafts SET created_at=?,"
            " source=COALESCE(source, ?) WHERE id=?",
            (_next_draft_stamp(conn, operator_user_id,
                               message_id, kind),
             None if source == "main" else source,
             newest["id"]))
        return 0
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, final,"
        " corrects_note_id, created_at, source)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (operator_user_id, message_id, kind, body, final_flag,
         corrects_note_id,
         _next_draft_stamp(conn, operator_user_id,
                           message_id, kind), source),
    )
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
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return evicted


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
            (_now().isoformat(), draft_id, operator_user_id,
             message_id, kind),
        )
    else:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id = (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (_now().isoformat(), operator_user_id,
             message_id, kind),
        )
    if cur.rowcount == 1:
        _cap_discarded(conn, operator_user_id, message_id, kind)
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
    cutoff = (_now() - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    if row["discarded_at"] < cutoff:
        conn.execute(
            "DELETE FROM support_drafts WHERE id=?", (draft_id,))
        return False, 0, True
    cur = conn.execute(
        "UPDATE support_drafts"
        " SET discarded_at=NULL, created_at=?"
        " WHERE id=? AND discarded_at IS NOT NULL"
        " AND discarded_at >= ?",
        (_next_draft_stamp(conn, operator_user_id,
                           message_id, kind), draft_id, cutoff),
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
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return True, evicted, False


def _clear_draft(conn, operator_user_id, message_id, kind,
                 draft_id=None, posted_body=None):
    """Clear one draft version (track BL).

    Posting clears only the version that was restored into
    the form, never a newer version parked from another tab
    meanwhile. A form rendered before versioning carries no
    draft id; it clears a version only when its body matches
    what was posted, so an unseen parked version survives.
    Discarded versions waiting out their undo window are
    never touched here; explicit discard is _discard_draft.
    """
    if draft_id is not None:
        conn.execute(
            "DELETE FROM support_drafts"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (draft_id, operator_user_id, message_id, kind),
        )
        return
    if posted_body is None:
        # No draft id and no posted body: the newest live
        # version goes.
        conn.execute(
            "DELETE FROM support_drafts WHERE id ="
            " (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (operator_user_id, message_id, kind),
        )
        return
    conn.execute(
        "DELETE FROM support_drafts WHERE id ="
        " (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL AND body=?"
        "  ORDER BY created_at DESC, id DESC LIMIT 1)",
        (operator_user_id, message_id, kind,
         redact_secrets(posted_body)),
    )


def _draft_versions_left(conn, operator_user_id, message_id,
                         kind):
    return conn.execute(
        "SELECT COUNT(*) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL",
        (operator_user_id, message_id, kind),
    ).fetchone()[0]
