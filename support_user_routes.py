"""User support routes (track HW).

Split verbatim from support_routes.py: the signed-in user
support thread page and its follow-up action. Shared helpers
and constants stay in support_routes.py and are imported from
there; support_routes re-exports both views lazily (module
__getattr__) so existing callers are unchanged and either
module can be imported first. Patch support_user_routes for
the moved views.
"""

from flask import (
    abort,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from support_routes import (
    MAX_BODY,
    MAX_SUBJECT,
    MAX_SUPPORT_PER_HOUR,
    MAX_THREAD_REPLIES,
    USER_PAGE_SIZE,
    _connect,
    _db,
    _events,
    _flag_injection_shaped,
    _insert_reply_capped,
    _login_required,
    _now,
    _page_args,
    _recent_support_writes,
    _threads,
    redact_secrets,
)


@_login_required
def support():
    error = None
    status = 200
    subject = ""
    body = ""
    sent = request.args.get("sent") == "1"
    full = request.args.get("full") == "1"
    closed = request.args.get("closed") == "1"
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        body = request.form.get("body", "").strip()
        if not subject or len(subject) > MAX_SUBJECT:
            error = "Give the message a subject of at most 120 characters."
            status = 400
        elif not body or len(body) > MAX_BODY:
            error = "Write a message of at most 4000 characters."
            status = 400
        else:
            with _connect(_db()) as conn:
                recent = _recent_support_writes(conn, session["user_id"])
                if recent >= MAX_SUPPORT_PER_HOUR:
                    error = (
                        "You have sent several messages in the last hour."
                        " Please wait before sending another."
                    )
                    status = 429
                else:
                    conn.execute(
                        "INSERT INTO support_messages"
                        " (user_id, subject, body, created_at)"
                        " VALUES (?, ?, ?, ?)",
                        (session["user_id"], redact_secrets(subject),
                         redact_secrets(body), _now().isoformat()),
                    )
                    conn.commit()
                    _flag_injection_shaped(
                        _db(), session["user_id"], subject, body)
            if error is None:
                return redirect(url_for("pilot.support", sent=1))
    with _connect(_db()) as conn:
        mine_total = conn.execute(
            "SELECT COUNT(*) FROM support_messages WHERE user_id=?",
            (session["user_id"],),
        ).fetchone()[0]
        page, pages = _page_args(mine_total, USER_PAGE_SIZE)
        # Newest first by id: ids never change, so pages stay
        # put while replies arrive on older threads.
        mine = [dict(r) for r in conn.execute(
            "SELECT id, subject, body, created_at, handled_at, closed_at"
            " FROM support_messages"
            " WHERE user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
            (session["user_id"], USER_PAGE_SIZE,
             (page - 1) * USER_PAGE_SIZE),
        )]
        replies = _threads(conn, [m["id"] for m in mine])
        events = _events(conn, [m["id"] for m in mine])
    for m in mine:
        m["replies"] = replies[m["id"]]
        # Thread history for the user (track BK): close and
        # reopen dates and the reopen reason, never operator
        # names and never notes.
        m["events"] = [
            {"event": e["event"], "detail": e["detail"],
             "created_at": e["created_at"]}
            for e in events[m["id"]]
            if e["event"] in ("closed", "reopened")]
        m["thread_full"] = len(m["replies"]) >= MAX_THREAD_REPLIES
    return render_template(
        "support.html", error=error, sent=sent, full=full,
        closed=closed,
        subject=subject, body=body,
        mine=mine, mine_total=mine_total,
        page=page, pages=pages,
        max_thread_replies=MAX_THREAD_REPLIES,
    ), status


@_login_required
def support_follow_up(message_id):
    body = request.form.get("body", "").strip()
    if not body or len(body) > MAX_BODY:
        return redirect(url_for("pilot.support", sent=0))
    with _connect(_db()) as conn:
        owned = conn.execute(
            "SELECT closed_at FROM support_messages"
            " WHERE id=? AND user_id=?",
            (message_id, session["user_id"]),
        ).fetchone()
        if not owned:
            abort(404)
        if owned["closed_at"]:
            return redirect(url_for("pilot.support", closed=1))
        if _recent_support_writes(conn, session["user_id"]) \
                >= MAX_SUPPORT_PER_HOUR:
            return redirect(url_for("pilot.support", sent=0))
        if not _insert_reply_capped(conn, message_id, "user", body):
            return redirect(url_for("pilot.support", full=1))
        # A follow-up reopens a handled thread.
        conn.execute(
            "UPDATE support_messages SET handled_at=NULL WHERE id=?",
            (message_id,),
        )
        conn.commit()
    return redirect(url_for("pilot.support", sent=1))

