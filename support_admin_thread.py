"""Admin support thread list and reply (track HH).

Split verbatim from support_inbox.py (the admin thread list
page plus the operator reply action, including the final
reply that closes a thread) with no behavior change: same
URLs, methods, and pilot.* endpoint names, registered by
support_inbox.register_admin() with bare endpoint names.
support_inbox re-exports every moved name identically; patch
this module, not support_inbox, for the moved views and
their helpers.
"""

import datetime

from flask import render_template, request, session, url_for

import store
from support_admin_drafts import _admin_back
from support_inbox_core import (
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
    ADMIN_PAGE_SIZE,
    DRAFT_UNDO_MINUTES,
    DRAFT_VERSION_CAP,
    MAX_BODY,
    MAX_THREAD_NOTES,
    MAX_THREAD_REPLIES,
    _admin_required,
    _admin_timezone,
    _annotate_notes,
    _clear_draft,
    _connect,
    _db,
    _discarded_drafts,
    _draft_versions_left,
    _events,
    _form_draft_id,
    _insert_reply_capped,
    _notes,
    _operator_drafts,
    _pop_restore_focus,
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
    for note_list in notes.values():
        _annotate_notes(note_list)
    drafts_by_message = {}
    older_by_message = {}
    for d in drafts:
        kinds = drafts_by_message.setdefault(d["message_id"], {})
        if d["kind"] in kinds:
            older_by_message.setdefault(
                d["message_id"], {}).setdefault(
                    d["kind"], []).append(d)
        else:
            kinds[d["kind"]] = d
    # Group discarded drafts per conversation and kind
    # (track BW): one undo form and one preserve-text
    # disclosure serve every version in the group, so each
    # discarded version no longer adds a summary tab stop.
    discarded_groups = []
    groups_by_key = {}
    for d in discarded_drafts:
        key = (d["message_id"], d["kind"])
        group = groups_by_key.get(key)
        if group is None:
            group = {"message_id": d["message_id"],
                     "kind": d["kind"],
                     "subject": d.get("subject") or "",
                     "drafts": []}
            groups_by_key[key] = group
            discarded_groups.append(group)
        group["drafts"].append(d)
    restore_focus = _pop_restore_focus(
        request.args.get("focus_nonce", ""),
        drafts_by_message)
    shown_ids = {m["id"] for m in rows}
    orphan_drafts = []
    for mid, kinds in drafts_by_message.items():
        if mid in shown_ids:
            continue
        for kind, d in kinds.items():
            d = dict(d)
            d["older"] = older_by_message.get(mid, {}).get(
                kind, [])
            orphan_drafts.append(d)
    for m in rows:
        m["replies"] = replies[m["id"]]
        m["notes"] = notes[m["id"]]
        # Superseded notes collapse behind a disclosure
        # (track BL); current and standalone notes stay
        # visible. Chain summaries stay visible either way.
        m["visible_notes"] = [n for n in m["notes"]
                              if not n["is_superseded"]]
        m["superseded_notes"] = [n for n in m["notes"]
                                 if n["is_superseded"]]
        m["chains"] = [n for n in m["notes"]
                       if n["id"] == n["chain_root"]
                       and len(n["chain_ids"]) > 1]
        m["events"] = events[m["id"]]
        m["drafts"] = drafts_by_message.get(m["id"], {})
        m["draft_older"] = older_by_message.get(m["id"], {})
        m["thread_version"] = versions[m["id"]]
        m["thread_full"] = len(m["replies"]) >= MAX_THREAD_REPLIES
    next_cursor = None
    if has_next and rows:
        last = rows[-1]
        next_cursor = _cursor_arg((
            last["handled_flag"], last["activity"], last["id"]))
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


@_admin_required
def admin_support_reply(message_id):
    body = request.form.get("body", "").strip()
    final = request.form.get("final") == "1"
    if body and len(body) <= MAX_BODY:
        with _connect(_db()) as conn:
            row = conn.execute(
                "SELECT closed_at FROM support_messages WHERE id=?",
                (message_id,),
            ).fetchone()
            if row is not None:
                if row["closed_at"]:
                    return _admin_back(closed=1)
                stale = _stale_warning(conn, message_id, request.form)
                if stale is not None:
                    return render_template(
                        "admin_support_stale.html", stale=stale,
                        message_id=message_id, body=body,
                        final=final, corrects_note_id="",
                        kind="reply",
                        cursor=request.args.get("cursor", ""),
                        snap=request.args.get("snap", ""),
                        action=url_for(
                            "pilot.admin_support_reply",
                            message_id=message_id,
                            cursor=request.args.get("cursor", ""),
                            snap=request.args.get("snap", "")),
                    ), 409
                if final:
                    if not _insert_final_reply(conn, message_id, body):
                        return _admin_back(closed=1)
                    operator = store.get_user_by_id(
                        _db(), session.get("user_id"))
                    _record_event(
                        conn, message_id, "closed",
                        operator["username"] if operator else None)
                    _clear_draft(conn, session.get("user_id"),
                                 message_id, "reply",
                                 _form_draft_id(), body)
                    store._audit(
                        conn, "support_thread_closed",
                        "Support conversation closed with final reply",
                        actor_user_id=session.get("user_id"),
                        message_id=message_id,
                    )
                    left = _draft_versions_left(
                        conn, session.get("user_id"),
                        message_id, "reply")
                    conn.commit()
                    return _admin_back(
                        done="final",
                        draft_left=1 if left else None)
                if not _insert_reply_capped(
                        conn, message_id, "operator", body):
                    return _admin_back(full=1)
                _clear_draft(conn, session.get("user_id"),
                             message_id, "reply",
                             _form_draft_id(), body)
                left = _draft_versions_left(
                    conn, session.get("user_id"),
                    message_id, "reply")
                conn.commit()
                return _admin_back(
                    done="reply",
                    draft_left=1 if left else None)
    return _admin_back()
