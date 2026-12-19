"""Admin support thread reply action (track MJ).

Split verbatim from support_admin_thread.py (the operator
reply action, including the final reply that closes a
thread) with no behavior change: same URL, method, and
pilot.admin_support_reply endpoint name, registered by
support_inbox.register_admin() with the bare endpoint name.
support_admin_thread re-exports the moved name identically;
patch this module, not support_admin_thread, for the moved
view and its helpers. Internal notes are never handled
here and stay out of user-facing pages and exports.
"""

from flask import render_template, request, session, url_for

import store
from support_admin_drafts import _admin_back
from support_inbox_core import (
    _insert_final_reply,
    _record_event,
    _stale_warning,
)
from support_routes import (
    MAX_BODY,
    _admin_required,
    _clear_draft,
    _connect,
    _db,
    _draft_versions_left,
    _form_draft_id,
    _insert_reply_capped,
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
