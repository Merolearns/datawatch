"""Admin support source fallback counter routes (track LT).

Split verbatim from support_inbox.py (the draft source
fallback counter reset action and the paginated reset
history page) with no behavior change: same URLs, methods,
and pilot.* endpoint names, registered through
support_inbox.register_admin().

Shared support helpers stay in support_routes.py and
support_admin_drafts.py and are imported from there;
support_inbox re-exports the moved names identically so
every existing caller is unchanged. Patch support_fallback
for the moved views.
"""

from flask import (
    render_template,
    request,
    session,
)

import store
from support_admin_drafts import _admin_back
from support_routes import (
    RESET_HISTORY_PAGE_SIZE,
    _admin_required,
    _admin_timezone,
    _connect,
    _db,
    _reset_entry,
)


@_admin_required
def admin_support_source_fallback_reset():
    """Reset the draft source fallback counter (track CH).

    The counter only ever rises, so once the operator has
    seen it and fixed whatever sent unknown source codes,
    resetting makes a fresh rise visible again instead of
    hiding in the old total. The audit entry records who
    reset it and the count it cleared, never any text or
    submitted code (none is stored).
    """
    with _connect(_db()) as conn:
        # One immediate transaction: capture, zero, and
        # audit together, so a concurrent increment or
        # reset cannot be lost or double-recorded. An
        # already-zero counter is a no-op with no audit
        # entry, so repeated posts cannot flood the log.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT total, last_at FROM"
            " support_source_fallback_counter WHERE id=1"
        ).fetchone()
        total = row[0] if row else 0
        if total:
            conn.execute(
                "UPDATE support_source_fallback_counter"
                " SET total = 0, last_at = NULL"
                " WHERE id = 1")
            store._audit(
                conn, "support_source_fallback_reset",
                "Draft source fallback counter reset",
                actor_user_id=session.get("user_id"),
                previous_total=total,
                previous_last_at=row[1],
            )
        conn.commit()
    return _admin_back(done="source_fallback_reset")

@_admin_required
def admin_support_source_fallback_resets():
    """Every fallback counter reset, paginated (track CO).

    The support page shows only the latest five; older
    resets lived only in the audit log. This page lists
    them all, newest first, aggregate only: time, who
    reset it, and the count it cleared, never any text
    or submitted code (none is stored). Pages walk by
    audit id, so a reset landing mid-browse cannot shift
    entries between pages.
    """
    raw_before = request.args.get("before")
    raw_after = request.args.get("after")
    before = request.args.get("before", type=int)
    after = request.args.get("after", type=int)
    # Bogus cursors clamp to the nearest page with a
    # notice (track CS), instead of an empty page that
    # looks like the history vanished. A cursor that is
    # not a positive whole number, both cursors at once,
    # or a cursor past either end of the history all
    # land on the closest real page.
    cursor_notice = ""
    if raw_before is not None and raw_after is not None:
        cursor_notice = (
            "That paging link named two directions at "
            "once, so you are on the newest page.")
        before = after = None
    elif raw_before is not None and (
            before is None or before <= 0):
        cursor_notice = (
            "That paging link was not valid, so you are "
            "on the newest page.")
        before = None
    elif raw_after is not None and (
            after is None or after <= 0):
        cursor_notice = (
            "That paging link was not valid, so you are "
            "on the newest page.")
        after = None
    with _connect(_db()) as conn:
        tz_name = _admin_timezone(conn)
        total, min_id, max_id = conn.execute(
            "SELECT COUNT(*), MIN(id), MAX(id)"
            " FROM audit_log WHERE"
            " event_type = 'support_source_fallback_reset'"
        ).fetchone()
        if total and after is not None and after >= max_id:
            cursor_notice = (
                "That paging link pointed past the newest "
                "reset, so you are on the newest page.")
            after = None
        elif total and after is not None and after < min_id:
            cursor_notice = (
                "That paging link pointed before the "
                "oldest reset, so you are on the oldest "
                "page.")
            # The newer-step fetch from below the oldest
            # id already returns the oldest page.
        elif total and before is not None and \
                before <= min_id:
            cursor_notice = (
                "That paging link pointed past the oldest "
                "reset, so you are on the oldest page.")
            # Fetch the oldest page directly below.
            before = None
            after = min_id - 1
        elif total and before is not None and \
                before > max_id + 1:
            cursor_notice = (
                "That paging link pointed past the newest "
                "reset, so you are on the newest page.")
            before = None
        base = ("SELECT a.id, a.created_at,"
                " a.metadata_json, u.username"
                " FROM audit_log a LEFT JOIN users u"
                " ON u.id = a.actor_user_id WHERE"
                " a.event_type ="
                " 'support_source_fallback_reset'")
        if after is not None:
            # Newer step (track CQ): the page of resets
            # immediately newer than the cursor, fetched
            # oldest-first so inserts above cannot shift
            # it, then shown newest first.
            rows = conn.execute(
                base + " AND a.id > ?"
                " ORDER BY a.id ASC LIMIT ?",
                (after, RESET_HISTORY_PAGE_SIZE + 1),
            ).fetchall()
            has_newer = len(rows) > RESET_HISTORY_PAGE_SIZE
            rows = list(reversed(
                rows[:RESET_HISTORY_PAGE_SIZE]))
        else:
            where = ""
            params = []
            if before is not None and before > 0:
                where = " AND a.id < ?"
                params.append(before)
            rows = conn.execute(
                base + where +
                " ORDER BY a.id DESC LIMIT ?",
                (*params, RESET_HISTORY_PAGE_SIZE + 1),
            ).fetchall()
            has_newer = None
            rows = rows[:RESET_HISTORY_PAGE_SIZE]
        if rows:
            if has_newer is None:
                has_newer = conn.execute(
                    "SELECT 1 FROM audit_log WHERE"
                    " event_type ="
                    " 'support_source_fallback_reset'"
                    " AND id > ? LIMIT 1",
                    (rows[0][0],)).fetchone() is not None
            has_older = conn.execute(
                "SELECT 1 FROM audit_log WHERE"
                " event_type ="
                " 'support_source_fallback_reset'"
                " AND id < ? LIMIT 1",
                (rows[-1][0],)).fetchone() is not None
        else:
            has_newer = has_older = False
    resets = [_reset_entry(r[1], r[2], r[3], tz_name)
              for r in rows]
    return render_template(
        "admin_fallback_resets.html", resets=resets,
        total=total, tz_name=tz_name or "",
        cursor_notice=cursor_notice,
        next_before=rows[-1][0] if has_older and rows
        else None,
        next_after=rows[0][0] if has_newer and rows
        else None,
        paged=bool(rows) and (has_newer or has_older),
    )
