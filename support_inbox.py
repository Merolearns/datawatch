"""Admin support inbox routes (track FG).

Split verbatim from support_routes.py (the admin inbox: thread
list, replies, notes, draft parking actions, reopen/handled,
source fallback resets) with no behavior change: same URLs,
methods, and pilot.* endpoint names, registered through the
explicit register_admin() table below with bare endpoint names.

Shared support helpers (connection, auth decorators, draft and
note machinery) stay in support_routes.py and are imported from
there; support_routes re-exports the moved names lazily so every
existing caller is unchanged and either module can be imported
first without a cycle. The draft actions and the back-to-inbox
helper moved to support_admin_drafts.py (track GU) and are
re-exported here identically. The thread list page and the
operator reply action moved to support_admin_thread.py
(track HH) and are re-exported here identically.
"""

from flask import (
    abort,
    render_template,
    request,
    session,
    url_for,
)

import store
from support_inbox_core import (  # noqa: F401  (some re-exported)
    _carry_clear_salt,
    _cursor_arg,
    _insert_final_reply,
    _make_snapshot,
    _parse_cursor,
    _parse_snapshot,
    _record_event,
    _snapshot_arg,
    _stale_warning,
    _thread_version,
)
from support_routes import (
    MAX_BODY,
    MAX_THREAD_NOTES,
    RESET_HISTORY_PAGE_SIZE,
    _admin_required,
    _admin_timezone,
    _clear_draft,
    _connect,
    _db,
    _draft_versions_left,
    _form_draft_id,
    _now,
    _reset_entry,
    redact_secrets,
)
from support_admin_thread import (  # noqa: F401  (re-exported)
    admin_support,
    admin_support_reply,
)
from support_admin_drafts import (  # noqa: F401  (re-exported)
    _admin_back,
    admin_support_draft_discard,
    admin_support_draft_restore,
    admin_support_draft_undiscard,
    admin_support_stale_back,
)


@_admin_required
def admin_support_note(message_id):
    """Internal operator note: admin surfaces only, ever.

    Notes carry the operator username and an audit entry.
    There is no edit: a correction is a new note, stated on
    the page, so the record of what was thought when stands.
    """
    body = request.form.get("body", "").strip()
    corrects_raw = request.form.get("corrects_note_id", "").strip()
    corrects_note_id = None
    if corrects_raw:
        try:
            corrects_note_id = int(corrects_raw)
        except ValueError:
            return _admin_back(bad_corrects=1)
    if body and len(body) <= MAX_BODY:
        operator = store.get_user_by_id(_db(), session.get("user_id"))
        with _connect(_db()) as conn:
            if conn.execute(
                "SELECT 1 FROM support_messages WHERE id=?",
                (message_id,),
            ).fetchone():
                if corrects_note_id is not None and not conn.execute(
                    "SELECT 1 FROM support_notes"
                    " WHERE id=? AND message_id=?",
                    (corrects_note_id, message_id),
                ).fetchone():
                    return _admin_back(bad_corrects=1)
                stale = _stale_warning(conn, message_id, request.form)
                if stale is not None:
                    return render_template(
                        "admin_support_stale.html", stale=stale,
                        message_id=message_id, body=body,
                        final=False, kind="note",
                        cursor=request.args.get("cursor", ""),
                        snap=request.args.get("snap", ""),
                        corrects_note_id=corrects_raw,
                        action=url_for(
                            "pilot.admin_support_note",
                            message_id=message_id,
                            cursor=request.args.get("cursor", ""),
                            snap=request.args.get("snap", "")),
                    ), 409
                cur = conn.execute(
                    "INSERT INTO support_notes"
                    " (message_id, author, body, created_at,"
                    " corrects_note_id)"
                    " SELECT ?, ?, ?, ?, ?"
                    " WHERE (SELECT COUNT(*) FROM support_notes"
                    " WHERE message_id=?) < ?",
                    (message_id,
                     operator["username"] if operator else None,
                     redact_secrets(body),
                     _now().isoformat(), corrects_note_id,
                     message_id,
                     MAX_THREAD_NOTES),
                )
                if cur.rowcount == 1:
                    _clear_draft(conn, session.get("user_id"),
                                 message_id, "note",
                                 _form_draft_id(), body)
                    store._audit(
                        conn, "support_note_added",
                        "Internal support note added",
                        actor_user_id=session.get("user_id"),
                        message_id=message_id, note_id=cur.lastrowid,
                        corrects_note_id=corrects_note_id,
                    )
                    left = _draft_versions_left(
                        conn, session.get("user_id"),
                        message_id, "note")
                    conn.commit()
                    return _admin_back(
                        done="note",
                        draft_left=1 if left else None)
                conn.commit()
                return _admin_back(note_full=1)
    return _admin_back()

@_admin_required
def admin_support_note_corrects(message_id, note_id):
    """Unlink or retarget a correction note (track BK).

    The note text never changes; only which earlier note it
    corrects. The target must be another note on the same
    thread, and the link must not form a cycle. Every change
    is audited with the old and new target ids, no body.
    """
    raw = request.form.get("corrects_note_id", "").strip()
    target = None
    if raw:
        try:
            target = int(raw)
        except ValueError:
            return _admin_back(bad_link=1)
    with _connect(_db()) as conn:
        # Immediate transaction: the cycle walk and the
        # update cannot race another operator retargeting
        # the same chain into a circle.
        conn.execute("BEGIN IMMEDIATE")
        seen_version = request.form.get("thread_version", "")
        if seen_version and seen_version != _thread_version(
                conn, message_id):
            conn.rollback()
            return _admin_back(bad_link=1)
        note = conn.execute(
            "SELECT corrects_note_id FROM support_notes"
            " WHERE id=? AND message_id=?",
            (note_id, message_id),
        ).fetchone()
        if note is None:
            abort(404)
        if target is not None:
            if target == note_id:
                return _admin_back(bad_link=1)
            # Walk the target chain: reaching this note would
            # close a cycle and break the chain view.
            seen = set()
            cur = target
            while cur is not None and cur not in seen:
                if cur == note_id:
                    return _admin_back(bad_link=1)
                seen.add(cur)
                row = conn.execute(
                    "SELECT corrects_note_id FROM support_notes"
                    " WHERE id=? AND message_id=?",
                    (cur, message_id),
                ).fetchone()
                if row is None:
                    return _admin_back(bad_link=1)
                cur = row["corrects_note_id"]
        if note["corrects_note_id"] == target:
            return _admin_back(done="note_link")
        conn.execute(
            "UPDATE support_notes SET corrects_note_id=?"
            " WHERE id=? AND message_id=?",
            (target, note_id, message_id),
        )
        reason = redact_secrets(" ".join(
            request.form.get("reason", "").split())[:200])
        operator = store.get_user_by_id(
            _db(), session.get("user_id"))
        detail = "note #%d now corrects %s" % (
            note_id,
            "note #%d" % target if target is not None
            else "no earlier note")
        detail += ": " + (reason if reason
                           else "no reason given")
        _record_event(
            conn, message_id, "note_link",
            operator["username"] if operator else None,
            detail=detail)
        store._audit(
            conn, "support_note_correction_changed",
            "Internal support note correction link changed",
            actor_user_id=session.get("user_id"),
            message_id=message_id, note_id=note_id,
            old_corrects_note_id=note["corrects_note_id"],
            new_corrects_note_id=target,
            # Audit metadata carries ids and booleans only;
            # the reason text lives in the admin history
            # event above, never in the audit log.
            reason_given=bool(reason),
        )
        conn.commit()
    return _admin_back(done="note_link")


@_admin_required
def admin_support_reopen(message_id):
    """Undo a final close (track BH).

    Clears the closed state and the final flag so the user
    can follow up and a second final reply can close the
    thread again. Close and reopen events stay in the admin
    history; the audit log records who reopened.
    """
    operator = store.get_user_by_id(_db(), session.get("user_id"))
    with _connect(_db()) as conn:
        cur = conn.execute(
            "UPDATE support_messages"
            " SET closed_at=NULL, handled_at=NULL"
            " WHERE id=? AND closed_at IS NOT NULL",
            (message_id,),
        )
        if cur.rowcount != 1:
            return _admin_back(not_closed=1)
        conn.execute(
            "UPDATE support_replies SET final=0, was_final=1"
            " WHERE message_id=? AND final=1",
            (message_id,),
        )
        reason = request.form.get("reason", "").strip()[:200]
        _record_event(
            conn, message_id, "reopened",
            operator["username"] if operator else None,
            detail=reason or None)
        store._audit(
            conn, "support_thread_reopened",
            "Support conversation reopened after final reply",
            actor_user_id=session.get("user_id"),
            message_id=message_id,
        )
        conn.commit()
    return _admin_back(done="reopened")

@_admin_required
def admin_support_handled(message_id):
    with _connect(_db()) as conn:
        conn.execute(
            "UPDATE support_messages SET handled_at=?"
            " WHERE id=? AND handled_at IS NULL",
            (_now().isoformat(), message_id),
        )
        conn.commit()
    return _admin_back(done="handled")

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


def register_admin(app):
    """Add the admin inbox routes with their original pilot.* names."""
    app.add_url_rule("/admin/support", "pilot.admin_support",
                     admin_support)
    app.add_url_rule("/admin/support/<int:message_id>/reply",
                     "pilot.admin_support_reply",
                     admin_support_reply, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/note",
                     "pilot.admin_support_note",
                     admin_support_note, methods=["POST"])
    app.add_url_rule(
        "/admin/support/<int:message_id>/note/<int:note_id>/corrects",
        "pilot.admin_support_note_corrects",
        admin_support_note_corrects, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/stale-back",
                     "pilot.admin_support_stale_back",
                     admin_support_stale_back, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/draft-discard",
                     "pilot.admin_support_draft_discard",
                     admin_support_draft_discard, methods=["POST"])
    app.add_url_rule(
        "/admin/support/<int:message_id>/draft-undiscard",
        "pilot.admin_support_draft_undiscard",
        admin_support_draft_undiscard, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/draft-restore",
                     "pilot.admin_support_draft_restore",
                     admin_support_draft_restore, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/reopen",
                     "pilot.admin_support_reopen",
                     admin_support_reopen, methods=["POST"])
    app.add_url_rule("/admin/support/<int:message_id>/handled",
                     "pilot.admin_support_handled",
                     admin_support_handled, methods=["POST"])
    app.add_url_rule("/admin/support/source-fallback-reset",
                     "pilot.admin_support_source_fallback_reset",
                     admin_support_source_fallback_reset,
                     methods=["POST"])
    app.add_url_rule("/admin/support/source-fallback-resets",
                     "pilot.admin_support_source_fallback_resets",
                     admin_support_source_fallback_resets)
