"""Admin support thread list page (track NI).

Split verbatim from support_admin_thread.py (the admin
thread list page, with snapshot paging over cursor
pagination) with no behavior change: same URL, method, and
pilot.admin_support endpoint name, registered by
support_inbox.register_admin() with the bare endpoint name.
support_admin_thread re-exports the moved name identically;
patch this module, not support_admin_thread, for the moved
view and its helpers. Internal support notes stay
admin-only: this page renders only for admins and notes are
never shown or exported to users. The draft grouping
assembly lives in support_admin_list_drafts (track RY);
patch that module for the grouping body. The per-row
assembly between the page query and the template render
lives in support_admin_list_rows (track VE); patch that
module for the assembly body. This module keeps its
_organize_drafts, _annotate_notes, and _cursor_arg
bindings because the leaf reads them through this
module's namespace at call time.
"""

import datetime

from flask import render_template, request, session

from support_admin_list_drafts import _organize_drafts  # noqa: F401
from support_admin_list_rows import _assemble_rows
from support_inbox_core import (
    _carry_clear_salt,
    _cursor_arg,  # noqa: F401
    _make_snapshot,
    _parse_cursor,
    _parse_snapshot,
    _snapshot_arg,
    _thread_version,
)
from support_routes import (
    ADMIN_PAGE_SIZE,
    DRAFT_UNDO_MINUTES,
    DRAFT_VERSION_CAP,
    MAX_THREAD_NOTES,
    MAX_THREAD_REPLIES,
    _admin_required,
    _admin_timezone,
    _annotate_notes,  # noqa: F401
    _connect,
    _db,
    _discarded_drafts,
    _events,
    _notes,
    _operator_drafts,
    _source_fallback_stats,
    _threads,
)


@_admin_required
def admin_support():
    # Snapshot paging (track BG) over cursor pagination: the
    # snapshot pins the message and reply id ceilings and the
    # moment handled state is judged at, so new activity
    # cannot move a thread across a page boundary while the
    # operator pages. Thread contents shown are current; only
    # the ordering and membership are pinned. Refresh starts
    # a new snapshot.
    cursor = _parse_cursor(request.args.get("cursor", ""))
    snap = _parse_snapshot(request.args.get("snap", ""))
    snap_invalid = bool(request.args.get("snap")) and snap is None
    with _connect(_db()) as conn:
        if snap is None:
            snap = _make_snapshot(conn)
            cursor = None
        epoch, max_msg, max_reply = snap
        snap_iso = datetime.datetime.fromtimestamp(
            epoch / 1000, datetime.timezone.utc).isoformat()
        handled_expr = (
            "(s.handled_at IS NOT NULL AND s.handled_at <= ?)")
        activity_expr = (
            "COALESCE((SELECT MAX(r.id) FROM support_replies r"
            " WHERE r.message_id = s.id AND r.id <= ?), 0)")
        total = conn.execute(
            "SELECT COUNT(*) FROM support_messages WHERE id <= ?",
            (max_msg,),
        ).fetchone()[0]
        unhandled = conn.execute(
            "SELECT COUNT(*) FROM support_messages"
            " WHERE id <= ?"
            " AND (handled_at IS NULL OR handled_at > ?)",
            (max_msg, snap_iso),
        ).fetchone()[0]
        newer = conn.execute(
            "SELECT (SELECT COUNT(*) FROM support_messages"
            " WHERE id > ?)"
            " + (SELECT COUNT(DISTINCT message_id)"
            " FROM support_replies WHERE id > ?)",
            (max_msg, max_reply),
        ).fetchone()[0]
        where = " WHERE s.id <= ?"
        params = [max_msg]
        if cursor is not None:
            handled, activity, mid = cursor
            where += (
                " AND (" + handled_expr + " > ?"
                " OR (" + handled_expr + " = ?"
                " AND " + activity_expr + " < ?)"
                " OR (" + handled_expr + " = ?"
                " AND " + activity_expr + " = ?"
                " AND s.id < ?))"
            )
            params += [snap_iso, handled,
                       snap_iso, handled, max_reply, activity,
                       snap_iso, handled, max_reply, activity, mid]
        rows = [dict(r) for r in conn.execute(
            "SELECT s.id, s.subject, s.body, s.created_at,"
            " s.handled_at, s.closed_at, u.username,"
            " " + handled_expr + " AS handled_flag,"
            " " + activity_expr + " AS activity"
            " FROM support_messages s"
            " JOIN users u ON u.id = s.user_id"
            + where +
            " ORDER BY handled_flag, activity DESC, s.id DESC"
            " LIMIT ?",
            (snap_iso, max_reply, *params, ADMIN_PAGE_SIZE + 1),
        )]
        has_next = len(rows) > ADMIN_PAGE_SIZE
        rows = rows[:ADMIN_PAGE_SIZE]
        replies = _threads(conn, [m["id"] for m in rows])
        notes = _notes(conn, [m["id"] for m in rows])
        events = _events(conn, [m["id"] for m in rows])
        versions = {m["id"]: _thread_version(conn, m["id"])
                    for m in rows}
        drafts = _operator_drafts(conn, session.get("user_id"))
        discarded_drafts = _discarded_drafts(
            conn, session.get("user_id"))
        (source_fallback_total, source_fallback_last,
         source_fallback_reset_at,
         source_fallback_reset_total,
         source_fallback_history) = \
            _source_fallback_stats(
                conn, _admin_timezone(conn))
        conn.commit()
    (next_cursor, discarded_groups, restore_focus,
     orphan_drafts) = _assemble_rows(
        rows, replies, notes, events, versions, drafts,
        discarded_drafts, request.args.get("focus_nonce", ""),
        has_next)
    return render_template(
        "admin_support.html", messages=rows,
        total=total, unhandled=unhandled, newer=newer,
        cursor=request.args.get("cursor", "") if cursor else "",
        snap=_snapshot_arg(snap),
        snap_time=datetime.datetime.fromtimestamp(
            epoch / 1000, datetime.timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"),
        next_cursor=next_cursor,
        full=request.args.get("full") == "1",
        closed=request.args.get("closed") == "1",
        note_full=request.args.get("note_full") == "1",
        bad_corrects=request.args.get("bad_corrects") == "1",
        not_closed=request.args.get("not_closed") == "1",
        snap_invalid=snap_invalid,
        orphan_drafts=orphan_drafts,
        bad_link=request.args.get("bad_link") == "1",
        draft_left=request.args.get("draft_left") == "1",
        draft_evicted=request.args.get("draft_evicted") == "1",
        draft_displaced=request.args.get(
            "draft_displaced") or "",
        draft_kept=request.args.get("draft_kept") or "",
        draft_extra=min(
            10, max(0, request.args.get(
                "draft_extra", 0, type=int) or 0)),
        discarded_groups=discarded_groups,
        source_fallback_total=source_fallback_total,
        source_fallback_last=source_fallback_last,
        source_fallback_reset_at=source_fallback_reset_at,
        source_fallback_reset_total=(
            source_fallback_reset_total),
        source_fallback_history=source_fallback_history,
        carry_clear_salt=_carry_clear_salt(),
        restore_focus=restore_focus,
        draft_undo_minutes=DRAFT_UNDO_MINUTES,
        draft_version_cap=DRAFT_VERSION_CAP,
        done=request.args.get("done", ""),
        max_thread_replies=MAX_THREAD_REPLIES,
        max_thread_notes=MAX_THREAD_NOTES,
    )
