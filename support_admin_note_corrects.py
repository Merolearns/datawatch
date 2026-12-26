"""Correction-link retarget body for admin support notes (track UD).

Split verbatim from support_admin_notes.py (the
admin_support_note_corrects view body) with no behavior
change: same URLs, methods, and pilot.* endpoint names,
registered through support_inbox.register_admin().
support_admin_notes keeps a thin _admin_required wrapper
under the original name, because pre-existing pins hold the
registered view's module home on support_admin_notes (the
track RC wrapper precedent); patch this module for the
retarget body.

Every collaborator is resolved through the
support_admin_notes module object at call time, so patches
to support_admin_notes globals govern this body exactly as
they governed the inline original. The import below sits
after the function definition on purpose: the two modules
are deliberate cycle participants, and this body only ever
dereferences the resident module while a request is being
served, never at import time. Do not move it.
"""


def admin_support_note_corrects(message_id, note_id):
    """Retarget body; the public wrapper and its docstring
    stay in support_admin_notes."""
    raw = _notes.request.form.get("corrects_note_id", "").strip()
    target = None
    if raw:
        try:
            target = int(raw)
        except ValueError:
            return _notes._admin_back(bad_link=1)
    with _notes._connect(_notes._db()) as conn:
        # Immediate transaction: the cycle walk and the
        # update cannot race another operator retargeting
        # the same chain into a circle.
        conn.execute("BEGIN IMMEDIATE")
        seen_version = _notes.request.form.get("thread_version", "")
        if seen_version and seen_version != _notes._thread_version(
                conn, message_id):
            conn.rollback()
            return _notes._admin_back(bad_link=1)
        note = conn.execute(
            "SELECT corrects_note_id FROM support_notes"
            " WHERE id=? AND message_id=?",
            (note_id, message_id),
        ).fetchone()
        if note is None:
            _notes.abort(404)
        if target is not None:
            if target == note_id:
                return _notes._admin_back(bad_link=1)
            # Walk the target chain: reaching this note would
            # close a cycle and break the chain view.
            seen = set()
            cur = target
            while cur is not None and cur not in seen:
                if cur == note_id:
                    return _notes._admin_back(bad_link=1)
                seen.add(cur)
                row = conn.execute(
                    "SELECT corrects_note_id FROM support_notes"
                    " WHERE id=? AND message_id=?",
                    (cur, message_id),
                ).fetchone()
                if row is None:
                    return _notes._admin_back(bad_link=1)
                cur = row["corrects_note_id"]
        if note["corrects_note_id"] == target:
            return _notes._admin_back(done="note_link")
        conn.execute(
            "UPDATE support_notes SET corrects_note_id=?"
            " WHERE id=? AND message_id=?",
            (target, note_id, message_id),
        )
        reason = _notes.redact_secrets(" ".join(
            _notes.request.form.get("reason", "").split())[:200])
        operator = _notes.store.get_user_by_id(
            _notes._db(), _notes.session.get("user_id"))
        detail = "note #%d now corrects %s" % (
            note_id,
            "note #%d" % target if target is not None
            else "no earlier note")
        detail += ": " + (reason if reason
                           else "no reason given")
        _notes._record_event(
            conn, message_id, "note_link",
            operator["username"] if operator else None,
            detail=detail)
        _notes.store._audit(
            conn, "support_note_correction_changed",
            "Internal support note correction link changed",
            actor_user_id=_notes.session.get("user_id"),
            message_id=message_id, note_id=note_id,
            old_corrects_note_id=note["corrects_note_id"],
            new_corrects_note_id=target,
            # Audit metadata carries ids and booleans only;
            # the reason text lives in the admin history
            # event above, never in the audit log.
            reason_given=bool(reason),
        )
        conn.commit()
    return _notes._admin_back(done="note_link")


import support_admin_notes as _notes  # noqa: E402  (call-time only)
