"""Admin support draft actions (track GU).

Split verbatim from support_inbox.py (the back-to-inbox
redirect helper plus the stale-warning go-back and the draft
discard, undiscard, and restore actions) with no behavior
change: same URLs, methods, and pilot.* endpoint names,
registered by support_inbox.register_admin() with bare
endpoint names. support_inbox re-exports every moved name
identically; patch this module, not support_inbox, for the
moved views and their helpers.
"""

from flask import redirect, request, session, url_for

from support_inbox_core import (
    _cursor_arg,
    _parse_cursor,
    _parse_snapshot,
    _snapshot_arg,
)
from support_routes import (
    DRAFT_VERSION_CAP,
    MAX_BODY,
    _admin_required,
    _cap_discarded,
    _connect,
    _db,
    _discard_draft,
    _flash_restore_focus,
    _form_draft_id,
    _next_draft_stamp,
    _now,
    _park_both_kinds,
    _save_draft,
    _undiscard_draft,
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
