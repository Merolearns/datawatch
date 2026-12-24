"""Support inbox write helpers (track RM).

The final-reply insert and the event recording, split
verbatim from support_inbox_core.py with no behavior
change. support_inbox_core re-exports both names
identically, and support_inbox and support_routes
re-export them onward. Patch this module for the write
bodies: patching a moved name through support_inbox_core
no longer affects the leaf-internal calls (the two
functions call each other's collaborators only through
the support_routes bindings below). The shared helpers
_now and redact_secrets are bound from support_routes,
their canonical home, the same objects the old code
imported. The moved functions pickle under this module
path, which did not exist before; old-path pickles
resolve through the support_inbox_core re-export.
"""

from support_routes import (
    _now,
    redact_secrets,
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
