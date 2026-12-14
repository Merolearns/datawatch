"""Pilot readiness surfaces (track BA).

In-product support route, beta terms draft page, and the pilot
success dashboard. Support messages stay in the database; no email
dependency. Nothing here sends anything to anyone.
"""

import datetime
import functools
import re
import sqlite3

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import checker
import store

bp = Blueprint("pilot", __name__)

MAX_SUPPORT_PER_HOUR = 5
MAX_SUBJECT = 120
MAX_BODY = 4000
ADMIN_PAGE_SIZE = 25

# Pilot success bar from the plan verdict: same contract on 3 or more
# separate deliveries, 1 report forwarded, 1 stated price or paid
# pilot. First milestone: 10 active pilots, 3 hitting repeat.
MILESTONE_ACTIVE_PILOTS = 10
MILESTONE_REPEAT_PILOTS = 3


def _db():
    return current_app.config["DB_PATH"]


def _connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            handled_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_replies (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    return conn


def _login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.method == "GET":
                return redirect(
                    url_for("login", next=request.full_path.rstrip("?"))
                )
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def _admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = store.get_user_by_id(_db(), session.get("user_id"))
        if not user or not user["is_admin"]:
            abort(404)
        return view(*args, **kwargs)

    return wrapped


_SECRET_PATTERNS = (
    # Share links are bearer credentials; API keys and tokens too.
    re.compile(r"/share/[A-Za-z0-9_-]{16,}(?:[?#][^\s]*)?"),
    re.compile(r"\b(?:sk|api|key|token)[-_][A-Za-z0-9_-]{12,}\b", re.I),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
)


def redact_secrets(text):
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _threads(conn, message_ids):
    """Replies grouped by message id, oldest first."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, author, body, created_at"
        " FROM support_replies WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped


def _recent_support_writes(conn, user_id):
    """New messages plus follow-ups in the last hour (one budget)."""
    hour_ago = (_now() - datetime.timedelta(hours=1)).isoformat()
    messages = conn.execute(
        "SELECT COUNT(*) FROM support_messages"
        " WHERE user_id=? AND created_at>=?",
        (user_id, hour_ago),
    ).fetchone()[0]
    follow_ups = conn.execute(
        "SELECT COUNT(*) FROM support_replies r"
        " JOIN support_messages m ON m.id = r.message_id"
        " WHERE m.user_id=? AND r.author='user'"
        " AND r.created_at>=?",
        (user_id, hour_ago),
    ).fetchone()[0]
    return messages + follow_ups


def _page_args(total):
    """Clamped 1-based page from the query string."""
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        page = 1
    pages = max(1, -(-total // ADMIN_PAGE_SIZE))
    return min(max(1, page), pages), pages


@bp.route("/support", methods=["GET", "POST"])
@_login_required
def support():
    error = None
    status = 200
    subject = ""
    body = ""
    sent = request.args.get("sent") == "1"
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
            if error is None:
                return redirect(url_for("pilot.support", sent=1))
    with _connect(_db()) as conn:
        mine_total = conn.execute(
            "SELECT COUNT(*) FROM support_messages WHERE user_id=?",
            (session["user_id"],),
        ).fetchone()[0]
        mine = [dict(r) for r in conn.execute(
            "SELECT id, subject, body, created_at, handled_at"
            " FROM support_messages"
            " WHERE user_id=? ORDER BY id DESC LIMIT 20",
            (session["user_id"],),
        )]
        replies = _threads(conn, [m["id"] for m in mine])
    for m in mine:
        m["replies"] = replies[m["id"]]
    return render_template(
        "support.html", error=error, sent=sent,
        subject=subject, body=body,
        mine=mine, mine_total=mine_total,
    ), status


@bp.route("/support/<int:message_id>/follow-up", methods=["POST"])
@_login_required
def support_follow_up(message_id):
    body = request.form.get("body", "").strip()
    if not body or len(body) > MAX_BODY:
        return redirect(url_for("pilot.support", sent=0))
    with _connect(_db()) as conn:
        owned = conn.execute(
            "SELECT 1 FROM support_messages WHERE id=? AND user_id=?",
            (message_id, session["user_id"]),
        ).fetchone()
        if not owned:
            abort(404)
        if _recent_support_writes(conn, session["user_id"]) \
                >= MAX_SUPPORT_PER_HOUR:
            return redirect(url_for("pilot.support", sent=0))
        conn.execute(
            "INSERT INTO support_replies"
            " (message_id, author, body, created_at)"
            " VALUES (?, 'user', ?, ?)",
            (message_id, redact_secrets(body), _now().isoformat()),
        )
        # A follow-up reopens a handled thread.
        conn.execute(
            "UPDATE support_messages SET handled_at=NULL WHERE id=?",
            (message_id,),
        )
        conn.commit()
    return redirect(url_for("pilot.support", sent=1))


@bp.route("/admin/support")
@_admin_required
def admin_support():
    with _connect(_db()) as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM support_messages"
        ).fetchone()[0]
        page, pages = _page_args(total)
        rows = [dict(r) for r in conn.execute(
            "SELECT s.id, s.subject, s.body, s.created_at, s.handled_at,"
            " u.username FROM support_messages s"
            " JOIN users u ON u.id = s.user_id"
            " ORDER BY s.handled_at IS NOT NULL,"
            " COALESCE((SELECT MAX(r.id) FROM support_replies r"
            " WHERE r.message_id = s.id), 0) DESC, s.id DESC"
            " LIMIT ? OFFSET ?",
            (ADMIN_PAGE_SIZE, (page - 1) * ADMIN_PAGE_SIZE),
        )]
        replies = _threads(conn, [m["id"] for m in rows])
    for m in rows:
        m["replies"] = replies[m["id"]]
    return render_template(
        "admin_support.html", messages=rows,
        total=total, page=page, pages=pages,
    )


@bp.route("/admin/support/<int:message_id>/reply", methods=["POST"])
@_admin_required
def admin_support_reply(message_id):
    body = request.form.get("body", "").strip()
    if body and len(body) <= MAX_BODY:
        with _connect(_db()) as conn:
            if conn.execute(
                "SELECT 1 FROM support_messages WHERE id=?",
                (message_id,),
            ).fetchone():
                conn.execute(
                    "INSERT INTO support_replies"
                    " (message_id, author, body, created_at)"
                    " VALUES (?, 'operator', ?, ?)",
                    (message_id, redact_secrets(body),
                     _now().isoformat()),
                )
                conn.commit()
    return redirect(url_for("pilot.admin_support"))


@bp.route("/admin/support/<int:message_id>/handled", methods=["POST"])
@_admin_required
def admin_support_handled(message_id):
    with _connect(_db()) as conn:
        conn.execute(
            "UPDATE support_messages SET handled_at=?"
            " WHERE id=? AND handled_at IS NULL",
            (_now().isoformat(), message_id),
        )
        conn.commit()
    return redirect(url_for("pilot.admin_support"))


@bp.route("/beta-terms")
def beta_terms():
    # Draft pending owner and attorney review: keep it out of
    # search indexes until it is final, so nobody relies on a
    # draft found through search. It stays linked in-product.
    from flask import make_response

    resp = make_response(render_template(
        "beta_terms.html",
        canonical_url=checker.public_base() + "/beta-terms",
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def pilot_dashboard(db_path):
    """Pilot criteria from measurement data. Truthful zeros when empty."""
    with _connect(db_path) as conn:
        # pilot_records is owned by events.init_schema; never create
        # a divergent subset schema here.
        pilots = conn.execute(
            "SELECT * FROM pilot_records ORDER BY id"
        ).fetchall() if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='pilot_records'"
        ).fetchone() else []
        pilot_repeat = conn.execute(
            "SELECT COUNT(DISTINCT p.user_id) FROM pilot_records p"
            " JOIN datasets d ON d.user_id = p.user_id"
            " WHERE d.measurement_repeat_3=1 AND p.user_id IS NOT NULL"
        ).fetchone()[0] if pilots and conn.execute(
            "SELECT 1 FROM pragma_table_info('datasets')"
            " WHERE name='measurement_repeat_3'"
        ).fetchone() else 0
        repeat_users = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM datasets"
            " WHERE measurement_repeat_3=1 AND user_id IS NOT NULL"
        ).fetchone()[0] if conn.execute(
            "SELECT 1 FROM pragma_table_info('datasets')"
            " WHERE name='measurement_repeat_3'"
        ).fetchone() else 0
        fix_list_opens = conn.execute(
            "SELECT COUNT(*) FROM measurement_events"
            " WHERE event_type='share_link_opened'"
        ).fetchone()[0] if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='measurement_events'"
        ).fetchone() else 0
    rows = [dict(r) for r in pilots]
    return {
        "pilots": rows,
        "active": sum(1 for r in rows if r.get("stage") != "churned"),
        "repeat_users": repeat_users,
        "pilot_repeat": pilot_repeat,
        "forwarded": sum(
            1 for r in rows
            if r.get("stage") in ("forwarded", "priced", "paid")
        ),
        "stated_price": sum(
            1 for r in rows if r.get("price_response") == "stated"
        ),
        "paid": sum(1 for r in rows if r.get("stage") == "paid"),
        "fix_list_opens": fix_list_opens,
        "milestone_active": MILESTONE_ACTIVE_PILOTS,
        "milestone_repeat": MILESTONE_REPEAT_PILOTS,
    }


@bp.route("/admin/pilots")
@_admin_required
def admin_pilots():
    dash = pilot_dashboard(_db())
    total = len(dash["pilots"])
    page, pages = _page_args(total)
    start = (page - 1) * ADMIN_PAGE_SIZE
    dash["pilots_page"] = dash["pilots"][start:start + ADMIN_PAGE_SIZE]
    return render_template(
        "admin_pilots.html", dash=dash,
        total=total, page=page, pages=pages,
    )


@bp.route("/account-help")
def account_help():
    """Signed-out fallback: recovery and lockout, no email promise."""
    return render_template(
        "account_help.html",
        canonical_url=checker.public_base() + "/account-help",
    )
