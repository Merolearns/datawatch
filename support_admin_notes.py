"""Admin support internal note routes (track JC).

Split verbatim from support_inbox.py (the internal operator
note action and the correction-link retarget action) with no
behavior change: same URLs, methods, and pilot.* endpoint
names, registered through support_inbox.register_admin().

Shared support helpers stay in support_routes.py,
support_inbox_core.py, and support_admin_drafts.py and are
imported from there; support_inbox re-exports the moved names
identically so every existing caller is unchanged. Patch
support_admin_notes for the moved views.
"""

from flask import (
    abort,
    render_template,
    request,
    session,
    url_for,
)

import store
from support_admin_drafts import _admin_back
from support_inbox_core import (
    _record_event,
    _stale_warning,
    _thread_version,
)
from support_routes import (
    MAX_BODY,
    MAX_THREAD_NOTES,
    _admin_required,
    _clear_draft,
    _connect,
    _db,
    _draft_versions_left,
    _form_draft_id,
    _now,
    redact_secrets,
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
