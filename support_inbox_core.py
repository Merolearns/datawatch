"""Admin support inbox helpers (track FW).

Cursor and snapshot parsing, final-reply and event recording,
thread version and stale-warning checks, and the carry-clear salt,
split verbatim from support_inbox.py with no behavior change.
support_inbox re-exports every moved name identically; patch this
module for internal calls. Shared support helpers stay in
support_routes.py and are imported from there.
The cursor and snapshot paging tokens live in
support_inbox_paging.py (track QX) and are re-exported
below.
"""

import re
import secrets

from flask import session

from support_routes import (
    _now,
    redact_secrets,
)

from support_inbox_paging import (  # noqa: F401  (re-exported)
    _cursor_arg,
    _make_snapshot,
    _parse_cursor,
    _parse_snapshot,
    _snapshot_arg,
)


def _insert_final_reply(conn, message_id, body):
    """One closing operator reply, allowed at the reply cap.

    Conditional insert: only when the thread is not already
    closed and carries no final reply, so a second final can
    never slip in. Marks the thread handled and closed.
    Returns True when inserted.
    """
    now = _now().isoformat()
    cur = conn.execute(
        "INSERT INTO support_replies"
        " (message_id, author, body, created_at, final)"
        " SELECT ?, 'operator', ?, ?, 1"
        " WHERE EXISTS (SELECT 1 FROM support_messages"
        " WHERE id=? AND closed_at IS NULL)"
        " AND NOT EXISTS (SELECT 1 FROM support_replies"
        " WHERE message_id=? AND final=1)",
        (message_id, redact_secrets(body), now,
         message_id, message_id),
    )
    if cur.rowcount != 1:
        return False
    conn.execute(
        "UPDATE support_messages"
        " SET closed_at=?, handled_at=COALESCE(handled_at, ?)"
        " WHERE id=?",
        (now, now, message_id),
    )
    return True

def _record_event(conn, message_id, event, actor, detail=None):
    conn.execute(
        "INSERT INTO support_events"
        " (message_id, event, actor, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (message_id, event, actor,
         redact_secrets(detail) if detail else None,
         _now().isoformat()),
    )

def _thread_version(conn, message_id):
    """Version stamp for the stale-thread warning (track BH).

    Last reply id, last note id, handled flag, closed flag.
    Reply and note forms carry it from page load; if it no
    longer matches at submit, another operator or the user
    changed the thread meanwhile and the operator is warned
    with what changed before posting. It is a warning, not a
    lock: two submits in the same instant can still both land.
    """
    row = conn.execute(
        "SELECT handled_at, closed_at FROM support_messages"
        " WHERE id=?", (message_id,),
    ).fetchone()
    if row is None:
        return None
    last_reply = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM support_replies"
        " WHERE message_id=?", (message_id,),
    ).fetchone()[0]
    last_note = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM support_notes"
        " WHERE message_id=?", (message_id,),
    ).fetchone()[0]
    last_event = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM support_events"
        " WHERE message_id=?", (message_id,),
    ).fetchone()[0]
    # Correction links can change without a new note (track
    # BK retarget), so fold the link state in too: count of
    # linked notes and the sum of their targets.
    link_count, link_sum = conn.execute(
        "SELECT COUNT(corrects_note_id),"
        " COALESCE(SUM(corrects_note_id), 0)"
        " FROM support_notes WHERE message_id=?", (message_id,),
    ).fetchone()
    return "%d.%d.%d.%d.%d.%d" % (
        last_reply, last_note,
        1 if row["handled_at"] else 0,
        1 if row["closed_at"] else 0,
        last_event, link_count * 1000003 + link_sum)

def _stale_warning(conn, message_id, form):
    """Warning context when the thread changed since page load.

    Returns None when the form carries no version (older form)
    or the version still matches, or the operator confirmed.
    """
    seen = form.get("thread_version", "")
    if not seen:
        return None
    current = _thread_version(conn, message_id)
    if current is None or current == seen:
        return None
    # Forms rendered before the link digest joined the
    # version carry five parts; matching on those five is
    # still current, not stale.
    if seen.count(".") == 4 and current.rsplit(".", 1)[0] == seen:
        return None
    # A confirmed post rechecks too: if the thread changed
    # again after the warning page loaded, warn again with
    # only the newest activity.
    try:
        parts = [int(p) for p in seen.split(".")]
        seen_reply, seen_note = parts[0], parts[1]
        seen_event = parts[4] if len(parts) > 4 else 0
    except (ValueError, IndexError):
        return None
    new_replies = [dict(r) for r in conn.execute(
        "SELECT author, body, created_at, final"
        " FROM support_replies"
        " WHERE message_id=? AND id>? ORDER BY id",
        (message_id, seen_reply))]
    new_notes = [dict(r) for r in conn.execute(
        "SELECT author, body, created_at FROM support_notes"
        " WHERE message_id=? AND id>? ORDER BY id",
        (message_id, seen_note))]
    new_events = [dict(r) for r in conn.execute(
        "SELECT event, actor, detail, created_at"
        " FROM support_events"
        " WHERE message_id=? AND id>? ORDER BY id",
        (message_id, seen_event))]
    row = conn.execute(
        "SELECT subject, handled_at, closed_at"
        " FROM support_messages WHERE id=?", (message_id,),
    ).fetchone()
    return {
        "subject": row["subject"],
        "handled_at": row["handled_at"],
        "closed_at": row["closed_at"],
        "new_replies": new_replies,
        "new_notes": new_notes,
        "new_events": new_events,
        "current_version": current,
    }

def _carry_clear_salt():
    """Per-session salt for cross-tab clear hashes (CM).

    The storage signal carries only a hash of the
    cleared text; unsalted, a short paste could be
    guessed back from that hash by anyone who read it
    inside its brief lifetime. The salt lives in the
    signed session and is rendered only on the admin
    support page, so every tab of this session hashes
    alike while the signal alone reveals nothing
    guessable. A new sign-in mints a fresh salt.
    """
    salt = session.get("carry_clear_salt")
    if not isinstance(salt, str) or \
            not re.fullmatch(r"[0-9a-f]{32}", salt):
        salt = secrets.token_hex(16)
        session["carry_clear_salt"] = salt
    return salt
