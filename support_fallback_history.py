"""Admin support fallback reset history page body (track VK).

Split verbatim from support_fallback.py (the paginated
reset history page of the draft source fallback counter)
with no behavior change: same cursor clamping and notices,
same page queries, same template and context. The
registered view stays in support_fallback as a thin
_admin_required wrapper under the original name, because
existing pins hold the view's module home on
support_fallback; the wrapper delegates here through this
module object at call time.

Every collaborator (the flask request and render_template,
the connection helpers, the admin timezone helper, the
reset entry formatter, and the page size) is resolved
through the support_fallback module object at call time,
so patching any of those names on support_fallback governs
this body exactly as it governed the inline original.
Patch support_fallback_history for this body: the wrapper
reads fallback_resets_page through this module object at
call time, so a patch on this module's attribute governs
calls through the wrapper. Patching
support_fallback.admin_support_source_fallback_resets
replaces only the wrapper binding.

fallback_resets_page pickles under this module's path,
which did not exist before the split; the registered view
still pickles under the support_fallback path through the
wrapper, exactly as before. No application module uses
pickle at runtime. Tracebacks from inside the page body
now show this module's frame, under the wrapper frame.
"""


def fallback_resets_page():
    """The reset history page body, moved from
    support_fallback.admin_support_source_fallback_resets
    (track VK); see that wrapper for the page contract."""
    raw_before = _support_fallback_module.request.args.get("before")
    raw_after = _support_fallback_module.request.args.get("after")
    before = _support_fallback_module.request.args.get("before", type=int)
    after = _support_fallback_module.request.args.get("after", type=int)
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
    with _support_fallback_module._connect(_support_fallback_module._db()) as conn:
        tz_name = _support_fallback_module._admin_timezone(conn)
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
                (after, _support_fallback_module.RESET_HISTORY_PAGE_SIZE + 1),
            ).fetchall()
            has_newer = len(rows) > _support_fallback_module.RESET_HISTORY_PAGE_SIZE
            rows = list(reversed(
                rows[:_support_fallback_module.RESET_HISTORY_PAGE_SIZE]))
        else:
            where = ""
            params = []
            if before is not None and before > 0:
                where = " AND a.id < ?"
                params.append(before)
            rows = conn.execute(
                base + where +
                " ORDER BY a.id DESC LIMIT ?",
                (*params, _support_fallback_module.RESET_HISTORY_PAGE_SIZE + 1),
            ).fetchall()
            has_newer = None
            rows = rows[:_support_fallback_module.RESET_HISTORY_PAGE_SIZE]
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
    resets = [_support_fallback_module._reset_entry(r[1], r[2], r[3], tz_name)
              for r in rows]
    return _support_fallback_module.render_template(
        "admin_fallback_resets.html", resets=resets,
        total=total, tz_name=tz_name or "",
        cursor_notice=cursor_notice,
        next_before=rows[-1][0] if has_older and rows
        else None,
        next_after=rows[0][0] if has_newer and rows
        else None,
        paged=bool(rows) and (has_newer or has_older),
    )


# Bottom import, do not move: the leaf resolves every
# collaborator through the support_fallback module object
# at call time, and support_fallback imports this module
# at its top for the delegating wrapper, so the two import
# orders both work (pinned).
import support_fallback as _support_fallback_module  # noqa: E402
