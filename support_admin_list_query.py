"""Snapshot-pinned page query for the admin support thread
list page (track VH).

Extracted verbatim from support_admin_list.admin_support:
the snapshot paging over cursor pagination. The snapshot
pins the message and reply id ceilings and the moment
handled state is judged at, so new activity cannot move a
thread across a page boundary while the operator pages.
Thread contents shown are current; only the ordering and
membership are pinned. Refresh starts a new snapshot. This
module loads the page rows with their replies, notes,
events, thread versions, the operator's drafts, and the
source fallback stats; the view keeps the per-row assembly
(support_admin_list_rows) and the template render. The
query runs only inside the admin-gated view, and the notes
it loads stay admin-only: internal support notes are never
shown or exported to users.

Every collaborator is resolved through the
support_admin_list module object at call time (the import
at the bottom of this module; do not move it above the
function definitions), so patching a name on
support_admin_list governs this body exactly as it governed
the inline original. Patch support_admin_list for
_parse_cursor, _parse_snapshot, _make_snapshot, _connect,
_db, _threads, _notes, _events, _thread_version,
_operator_drafts, _discarded_drafts,
_source_fallback_stats, _admin_timezone, ADMIN_PAGE_SIZE,
and datetime; patch this module for the query body itself.
Patching this module's _load_page name does not rebind the
binding support_admin_list imported; patch
support_admin_list._load_page to intercept the view (zero
existing patch sites on the new name).

One sanctioned change from the inline original: the
operator's user id arrives as a parameter the view reads
from the session once, where the inline block read it from
the session at each draft query; the session cannot change
mid-request, so the queries see the same id.

The moved block was previously inline and unpicklable by
path; _load_page pickles under this module's path, and no
application module uses pickle at runtime.
"""


def _load_page(cursor_text, snap_text, user_id):
    cursor = _support_admin_list_module._parse_cursor(
        cursor_text)
    snap = _support_admin_list_module._parse_snapshot(
        snap_text)
    snap_invalid = bool(snap_text) and snap is None
    with _support_admin_list_module._connect(
            _support_admin_list_module._db()) as conn:
        if snap is None:
            snap = _support_admin_list_module._make_snapshot(
                conn)
            cursor = None
        epoch, max_msg, max_reply = snap
        dt = _support_admin_list_module.datetime
        snap_iso = dt.datetime.fromtimestamp(
            epoch / 1000, dt.timezone.utc).isoformat()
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
            (snap_iso, max_reply, *params,
             _support_admin_list_module.ADMIN_PAGE_SIZE + 1),
        )]
        has_next = len(rows) > \
            _support_admin_list_module.ADMIN_PAGE_SIZE
        rows = rows[:_support_admin_list_module.ADMIN_PAGE_SIZE]
        replies = _support_admin_list_module._threads(
            conn, [m["id"] for m in rows])
        notes = _support_admin_list_module._notes(
            conn, [m["id"] for m in rows])
        events = _support_admin_list_module._events(
            conn, [m["id"] for m in rows])
        versions = {m["id"]:
                    _support_admin_list_module._thread_version(
                        conn, m["id"])
                    for m in rows}
        drafts = _support_admin_list_module._operator_drafts(
            conn, user_id)
        discarded_drafts = \
            _support_admin_list_module._discarded_drafts(
                conn, user_id)
        (source_fallback_total, source_fallback_last,
         source_fallback_reset_at,
         source_fallback_reset_total,
         source_fallback_history) = \
            _support_admin_list_module._source_fallback_stats(
                conn,
                _support_admin_list_module._admin_timezone(conn))
        conn.commit()
    return (cursor, snap, snap_invalid, epoch, total, unhandled,
            newer, rows, has_next, replies, notes, events,
            versions, drafts, discarded_drafts,
            source_fallback_total, source_fallback_last,
            source_fallback_reset_at,
            source_fallback_reset_total,
            source_fallback_history)


import support_admin_list as _support_admin_list_module  # noqa: E402
