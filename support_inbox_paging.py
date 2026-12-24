"""Admin support inbox paging tokens (track QX).

Cursor and snapshot encoding and parsing, split verbatim from
support_inbox_core.py with no behavior change.
support_inbox_core re-exports every moved name identically;
patch this module for internal calls. The signing helpers
stay in support_routes.py and are imported from there.
"""

import hmac

from support_routes import (
    _cursor_sig,
    _now,
    _snapshot_sig,
)


def _cursor_arg(cursor):
    return "%d.%d.%d.%s" % (*cursor, _cursor_sig(*cursor))

def _parse_cursor(raw):
    """Admin list cursor: handled flag, last activity, id.

    HMAC-signed like the snapshot (track BH): a tampered or
    unsigned cursor returns None, which the list treats as
    the first page instead of erroring or skipping threads.
    """
    if not raw:
        return None
    parts = raw.split(".")
    if len(parts) != 4:
        return None
    try:
        handled, activity, mid = (int(p) for p in parts[:3])
    except ValueError:
        return None
    if handled not in (0, 1) or activity < 0 or mid < 1:
        return None
    if not hmac.compare_digest(
            parts[3], _cursor_sig(handled, activity, mid)):
        return None
    return handled, activity, mid

def _parse_snapshot(raw):
    """Admin paging snapshot: epoch, max message id, max reply id.

    Pinning all three keeps page order stable while new
    messages, replies, and handled marks arrive: activity and
    handled state are judged as of the snapshot, so nothing
    moves across a page boundary mid-paging. The parameter is
    HMAC-signed with the app secret (track BH): a tampered or
    unsigned snapshot returns None, which the list treats as a
    fresh first page instead of erroring.
    """
    if not raw:
        return None
    parts = raw.split(".")
    if len(parts) != 4:
        return None
    try:
        epoch, max_msg, max_reply = (int(p) for p in parts[:3])
    except ValueError:
        return None
    if not hmac.compare_digest(
            parts[3], _snapshot_sig(epoch, max_msg, max_reply)):
        return None
    if epoch < 0 or max_msg < 0 or max_reply < 0:
        return None
    if max_msg > 2**63 - 1 or max_reply > 2**63 - 1:
        return None
    if epoch > int(_now().timestamp() * 1000) + 60000:
        return None
    return epoch, max_msg, max_reply

def _make_snapshot(conn):
    epoch = int(_now().timestamp() * 1000)
    max_msg = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM support_messages"
    ).fetchone()[0]
    max_reply = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM support_replies"
    ).fetchone()[0]
    return epoch, max_msg, max_reply

def _snapshot_arg(snap):
    return "%d.%d.%d.%s" % (*snap, _snapshot_sig(*snap))
