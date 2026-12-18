"""Shared support thread helpers (track IK).

Split verbatim from support_routes.py: injection-shaped text
flagging, reply and event grouping, the shared hourly write
budget, clamped paging, the capped reply insert, and the
cursor and snapshot signatures, with no behavior change.
support_routes re-exports every moved name identically so
existing callers are unchanged; patch this module, not
support_routes, for the moved helpers.
"""

import datetime
import hashlib
import hmac
import re

from flask import current_app, request

import store
from support_drafts import _now, redact_secrets

ADMIN_PAGE_SIZE = 25
# A thread holds at most this many replies (both sides). Past
# that, the honest path is a fresh message, not a longer thread.
MAX_THREAD_REPLIES = 50


_INJECTION_SHAPED = re.compile(
    r"<\s*(?:script|iframe|svg|img)\b|javascript\s*:|"
    r"ignore\s+(?:all\s+)?previous\s+instructions|"
    r"reveal\s+(?:the\s+)?(?:system\s+prompt|secret)|"
    r"you\s+are\s+now\s+(?:an?\s+)?(?:admin|system)",
    re.I)


def _flag_injection_shaped(db_path, user_id, *texts):
    # Track EB: injection-shaped support text is stored as data
    # (redacted, escaped on render) and flagged in the audit log
    # by surface only, never with the payload itself.
    if any(_INJECTION_SHAPED.search(t or "") for t in texts):
        store.audit_security_event(
            db_path, user_id, "injection_shaped_input", "support")


def _threads(conn, message_ids):
    """Replies grouped by message id, oldest first."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, author, body, created_at, final,"
        " was_final"
        " FROM support_replies WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped


def _recent_support_writes(conn, user_id):
    """New messages plus follow-ups in the last hour (one budget)."""
    hour_ago = (_now() - datetime.timedelta(hours=1)).isoformat()
    messages = conn.execute(
        "SELECT COUNT(*) FROM support_messages"
        " WHERE user_id=? AND created_at>=?",
        (user_id, hour_ago),
    ).fetchone()[0]
    follow_ups = conn.execute(
        "SELECT COUNT(*) FROM support_replies r"
        " JOIN support_messages m ON m.id = r.message_id"
        " WHERE m.user_id=? AND r.author='user'"
        " AND r.created_at>=?",
        (user_id, hour_ago),
    ).fetchone()[0]
    return messages + follow_ups


def _page_args(total, size=ADMIN_PAGE_SIZE):
    """Clamped 1-based page from the query string."""
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        page = 1
    pages = max(1, -(-total // size))
    return min(max(1, page), pages), pages


def _insert_reply_capped(conn, message_id, author, body):
    """Insert a reply only under the cap, atomically.

    One conditional statement, so concurrent user and operator
    replies at the boundary cannot both slip past a
    check-then-insert race. Returns True when inserted.
    """
    cur = conn.execute(
        "INSERT INTO support_replies"
        " (message_id, author, body, created_at)"
        " SELECT ?, ?, ?, ?"
        " WHERE (SELECT COUNT(*) FROM support_replies"
        " WHERE message_id=?) < ?"
        " AND EXISTS (SELECT 1 FROM support_messages"
        " WHERE id=? AND closed_at IS NULL)",
        (message_id, author, redact_secrets(body),
         _now().isoformat(), message_id, MAX_THREAD_REPLIES,
         message_id),
    )
    return cur.rowcount == 1


def _cursor_sig(handled, activity, mid):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-cursor:%d.%d.%d" % (handled, activity, mid)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


def _snapshot_sig(epoch, max_msg, max_reply):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-snap:%d.%d.%d" % (epoch, max_msg, max_reply)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


def _events(conn, message_ids):
    """Close and reopen history grouped by message id."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, event, actor, detail, created_at"
        " FROM support_events WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped

