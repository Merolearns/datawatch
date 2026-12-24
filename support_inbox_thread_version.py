"""Support thread version and stale-warning checks (track RK).

The thread version stamp and the stale-thread warning context,
split verbatim from support_inbox_core.py with no behavior
change. support_inbox_core re-exports both names identically,
and support_inbox and support_routes re-export them onward;
patch this module for the version computation itself.
"""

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
