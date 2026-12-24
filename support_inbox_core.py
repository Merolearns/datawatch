"""Admin support inbox helpers (track FW).

Cursor and snapshot parsing, final-reply and event recording,
thread version and stale-warning checks, and the carry-clear salt,
split verbatim from support_inbox.py with no behavior change.
support_inbox re-exports every moved name identically; patch this
module for internal calls. Shared support helpers stay in
support_routes.py and are imported from there.
The cursor and snapshot paging tokens live in
support_inbox_paging.py (track QX) and are re-exported
below. The thread version stamp and stale-warning checks
live in support_inbox_thread_version.py (track RK) and
are re-exported below.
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

from support_inbox_thread_version import (  # noqa: F401  (re-exported)
    _stale_warning,
    _thread_version,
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
