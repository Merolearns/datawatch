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
module for the assembly body. The snapshot-pinned page
query lives in support_admin_list_query (track VH); patch
that module for the query body. This module keeps its
query and assembly collaborator bindings because the
leaves read them through this module's namespace at call
time.
"""

import datetime

from flask import render_template, request, session

from support_admin_list_drafts import _organize_drafts  # noqa: F401
from support_admin_list_query import _load_page
from support_admin_list_rows import _assemble_rows
from support_inbox_core import (
    _carry_clear_salt,
    _cursor_arg,  # noqa: F401
    _make_snapshot,  # noqa: F401
    _parse_cursor,  # noqa: F401
    _parse_snapshot,  # noqa: F401
    _snapshot_arg,
    _thread_version,  # noqa: F401
)
from support_routes import (
    ADMIN_PAGE_SIZE,  # noqa: F401
    DRAFT_UNDO_MINUTES,
    DRAFT_VERSION_CAP,
    MAX_THREAD_NOTES,
    MAX_THREAD_REPLIES,
    _admin_required,
    _admin_timezone,  # noqa: F401
    _annotate_notes,  # noqa: F401
    _connect,  # noqa: F401
    _db,  # noqa: F401
    _discarded_drafts,  # noqa: F401
    _events,  # noqa: F401
    _notes,  # noqa: F401
    _operator_drafts,  # noqa: F401
    _source_fallback_stats,  # noqa: F401
    _threads,  # noqa: F401
)


@_admin_required
def admin_support():
    # Snapshot paging (track BG) over cursor pagination: the
    # snapshot pins the message and reply id ceilings and the
    # moment handled state is judged at, so new activity
    # cannot move a thread across a page boundary while the
    # operator pages. Thread contents shown are current; only
    # the ordering and membership are pinned. Refresh starts
    # a new snapshot. The query itself lives in
    # support_admin_list_query (track VH).
    (cursor, snap, snap_invalid, epoch, total, unhandled,
     newer, rows, has_next, replies, notes, events, versions,
     drafts, discarded_drafts, source_fallback_total,
     source_fallback_last, source_fallback_reset_at,
     source_fallback_reset_total,
     source_fallback_history) = _load_page(
        request.args.get("cursor", ""),
        request.args.get("snap", ""), session.get("user_id"))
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
