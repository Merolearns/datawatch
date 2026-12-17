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
first without a cycle.
"""

import datetime
import hmac
import re
import secrets

from flask import (
    abort,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import store
from support_routes import (
    ADMIN_PAGE_SIZE,
    DRAFT_UNDO_MINUTES,
    DRAFT_VERSION_CAP,
    MAX_BODY,
    MAX_THREAD_NOTES,
    MAX_THREAD_REPLIES,
    RESET_HISTORY_PAGE_SIZE,
    _admin_required,
    _admin_timezone,
    _annotate_notes,
    _cap_discarded,
    _clear_draft,
    _connect,
    _cursor_sig,
    _db,
    _discard_draft,
    _discarded_drafts,
    _draft_versions_left,
    _events,
    _flash_restore_focus,
    _form_draft_id,
    _insert_reply_capped,
    _next_draft_stamp,
    _notes,
    _now,
    _operator_drafts,
    _park_both_kinds,
    _pop_restore_focus,
    _reset_entry,
    _save_draft,
    _snapshot_sig,
    _source_fallback_stats,
    _threads,
    _undiscard_draft,
    redact_secrets,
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

def _insert_final_reply(conn, message_id, body):
    """One closing operator reply, allowed at the reply cap.

    Conditional insert: only when the thread is not already
    closed and carries no final reply, so a second final can
    never slip in. Marks the thread handled and closed.
    Returns True when inserted.
    """
    now = _now().isoformat()
    cur = conn.execute(
        "INSERT INTO support_replies"
        " (message_id, author, body, created_at, final)"
        " SELECT ?, 'operator', ?, ?, 1"
        " WHERE EXISTS (SELECT 1 FROM support_messages"
        " WHERE id=? AND closed_at IS NULL)"
        " AND NOT EXISTS (SELECT 1 FROM support_replies"
        " WHERE message_id=? AND final=1)",
        (message_id, redact_secrets(body), now,
         message_id, message_id),
    )
    if cur.rowcount != 1:
        return False
    conn.execute(
        "UPDATE support_messages"
        " SET closed_at=?, handled_at=COALESCE(handled_at, ?)"
        " WHERE id=?",
        (now, now, message_id),
    )
    return True

def _record_event(conn, message_id, event, actor, detail=None):
    conn.execute(
        "INSERT INTO support_events"
        " (message_id, event, actor, detail, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (message_id, event, actor,
         redact_secrets(detail) if detail else None,
         _now().isoformat()),
    )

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

def _carry_clear_salt():
    """Per-session salt for cross-tab clear hashes (CM).

    The storage signal carries only a hash of the
    cleared text; unsalted, a short paste could be
    guessed back from that hash by anyone who read it
    inside its brief lifetime. The salt lives in the
    signed session and is rendered only on the admin
    support page, so every tab of this session hashes
    alike while the signal alone reveals nothing
    guessable. A new sign-in mints a fresh salt.
    """
    salt = session.get("carry_clear_salt")
    if not isinstance(salt, str) or \
            not re.fullmatch(r"[0-9a-f]{32}", salt):
        salt = secrets.token_hex(16)
        session["carry_clear_salt"] = salt
    return salt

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

def _admin_back(done=None, **extra):
    """Return to the admin page the form was on, snapshot and
    cursor intact, so acting on a thread never reshuffles the
    pages being worked through."""
    cursor = _parse_cursor(request.args.get("cursor", ""))
    snap = _parse_snapshot(request.args.get("snap", ""))
    args = {}
    if snap is not None:
        args["snap"] = _snapshot_arg(snap)
    if cursor is not None:
        args["cursor"] = _cursor_arg(cursor)
    if done:
        args["done"] = done
    args.update(extra)
    return redirect(url_for("pilot.admin_support", **args))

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
def admin_support_stale_back(message_id):
    """Park unsent text and return to the thread (track BK).

    The stale warning go-back used to discard the operator
    text. It is now saved as a private draft for this
    operator and restored into the form on the admin page,
    where it stays until posted or discarded.
    """
    body = request.form.get("body", "").strip()
    kind = request.form.get("kind", "reply")
    if kind not in ("reply", "note"):
        kind = "reply"
    corrects_note_id = None
    raw = request.form.get("corrects_note_id", "").strip()
    if raw:
        try:
            corrects_note_id = int(raw)
        except ValueError:
            corrects_note_id = None
    if body and len(body) <= MAX_BODY:
        with _connect(_db()) as conn:
            if conn.execute(
                "SELECT 1 FROM support_messages WHERE id=?",
                (message_id,),
            ).fetchone():
                evicted = _save_draft(
                    conn, session.get("user_id"), message_id,
                    kind, body,
                    final=request.form.get("final") == "1",
                    corrects_note_id=corrects_note_id,
                    source="main")
                conn.commit()
                return _admin_back(
                    done="draft_parked",
                    draft_evicted=1 if evicted else None)
    return _admin_back()

@_admin_required
def admin_support_draft_discard(message_id):
    kind = request.form.get("kind", "reply")
    if kind not in ("reply", "note"):
        kind = "reply"
    with _connect(_db()) as conn:
        discarded = _discard_draft(
            conn, session.get("user_id"), message_id, kind,
            _form_draft_id())
        conn.commit()
    if not discarded:
        return _admin_back(done="draft_undo_gone")
    return _admin_back(done="draft_discarded")

@_admin_required
def admin_support_draft_undiscard(message_id):
    """Undo a discard inside the window (track BM)."""
    kind = request.form.get("kind", "reply")
    if kind not in ("reply", "note"):
        kind = "reply"
    with _connect(_db()) as conn:
        (displaced, already, park_evicted,
         extra_parked) = _park_both_kinds(
            conn, session.get("user_id"), message_id, kind)
        draft_id = _form_draft_id()
        row = conn.execute(
            "SELECT body FROM support_drafts"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?",
            (draft_id, session.get("user_id"),
             message_id, kind)).fetchone()
        restored, evicted, expired = _undiscard_draft(
            conn, session.get("user_id"), message_id, kind,
            draft_id)
        conn.commit()
        focus_nonce = None
        if restored and row is not None:
            focus_nonce = _flash_restore_focus(
                message_id, kind, draft_id, row["body"])
    if not restored:
        return _admin_back(
            done="draft_undo_expired" if expired
            else "draft_undo_gone",
            draft_displaced=displaced, draft_kept=already,
            draft_extra=extra_parked or None)
    return _admin_back(
        done="draft_undiscarded",
        focus_nonce=focus_nonce,
        draft_evicted=1 if (evicted or park_evicted) else None,
        draft_displaced=displaced, draft_kept=already,
        draft_extra=extra_parked or None)

@_admin_required
def admin_support_draft_restore(message_id):
    """Restore an older draft version (track BL).

    Picking a version makes it the newest, so it is the one
    restored into the form; the version it replaced stays
    listed as an older version, nothing is overwritten.
    """
    kind = request.form.get("kind", "reply")
    if kind not in ("reply", "note"):
        kind = "reply"
    draft_id = _form_draft_id()
    displaced = None
    already = None
    evicted = 0
    extra_parked = 0
    if draft_id is not None:
        with _connect(_db()) as conn:
            live = conn.execute(
                "SELECT id, body FROM support_drafts"
                " WHERE id=? AND operator_user_id=?"
                " AND message_id=? AND kind=?"
                " AND discarded_at IS NULL",
                (draft_id, session.get("user_id"),
                 message_id, kind)).fetchone()
            if live is None:
                return _admin_back(done="draft_undo_gone")
            (displaced, already, evicted,
             extra_parked) = _park_both_kinds(
                conn, session.get("user_id"), message_id, kind)
            # Parking may have evicted the target itself when
            # the cap was full; the version the operator
            # picked still wins and becomes the newest.
            conn.execute(
                "UPDATE support_drafts"
                " SET discarded_at=NULL, created_at=?"
                " WHERE id=? AND operator_user_id=?"
                " AND message_id=? AND kind=?",
                (_next_draft_stamp(
                    conn, session.get("user_id"),
                    message_id, kind),
                 draft_id, session.get("user_id"),
                 message_id, kind),
            )
            # Reviving an evicted target can leave cap+1 live
            # versions; drop the oldest other version into
            # the undoable discarded state so the cap holds.
            cur = conn.execute(
                "UPDATE support_drafts SET discarded_at=?"
                " WHERE operator_user_id=? AND message_id=?"
                " AND kind=? AND discarded_at IS NULL"
                " AND id != ?"
                " AND id NOT IN (SELECT id FROM support_drafts"
                "  WHERE operator_user_id=? AND message_id=?"
                "  AND kind=? AND discarded_at IS NULL"
                "  AND id != ?"
                "  ORDER BY created_at DESC, id DESC LIMIT ?)",
                (_now().isoformat(), session.get("user_id"),
                 message_id, kind, draft_id,
                 session.get("user_id"), message_id, kind,
                 draft_id, DRAFT_VERSION_CAP - 1),
            )
            if cur.rowcount:
                evicted += cur.rowcount
                _cap_discarded(
                    conn, session.get("user_id"),
                    message_id, kind)
            conn.commit()
            focus_nonce = _flash_restore_focus(
                message_id, kind, draft_id, live["body"])
    return _admin_back(
        done="draft_restored",
        focus_nonce=locals().get("focus_nonce"),
        draft_evicted=1 if evicted else None,
        draft_displaced=displaced, draft_kept=already,
        draft_extra=extra_parked or None)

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
