"""Support routes module (track EL).

Extracted verbatim from pilot.py (the in-product support route
group: user support thread, admin support inbox, drafts, notes,
fallback resets) with no behavior change: same URLs, methods, and
endpoint names (pilot.support, pilot.admin_support, and friends).
The only mechanical edits are route decorators replaced by the
explicit register() table at the bottom.

Registration uses app.add_url_rule directly instead of
register_blueprint because stock Flask prefixes blueprint endpoints
with the blueprint name and these routes predate the extraction:
their pilot.* endpoint names are part of the app route map
identity, pinned by tests/test_support_blueprint_el.py. There is
deliberately no Blueprint object here: the register() table is the
sole route definition, so nothing can drift or double-register.
pilot.py re-exports the moved names so existing callers are
unchanged. Registration order note: the support rules now register
after the remaining pilot rules instead of interleaved; no support
pattern overlaps a remaining pilot pattern (distinct literals and
int converters), so matching precedence is unchanged.
"""

import datetime
import functools
import hashlib
import hmac
import re

from flask import (
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import dbconn
import store
import support_drafts
import support_notes

# Track EO draft split: draft parking/restore lives in
# support_drafts.py; re-exported here so every existing
# caller is unchanged.
MAX_BODY = support_drafts.MAX_BODY
_SECRET_PATTERNS = support_drafts._SECRET_PATTERNS
redact_secrets = support_drafts.redact_secrets
_now = support_drafts._now
DRAFT_MAX_AGE_DAYS = support_drafts.DRAFT_MAX_AGE_DAYS
DRAFT_VERSION_CAP = support_drafts.DRAFT_VERSION_CAP
DRAFT_UNDO_MINUTES = support_drafts.DRAFT_UNDO_MINUTES
DRAFT_DISCARDED_CAP = support_drafts.DRAFT_DISCARDED_CAP
DRAFT_PREVIEW_CHARS = support_drafts.DRAFT_PREVIEW_CHARS
DRAFT_PREVIEW_LINES = support_drafts.DRAFT_PREVIEW_LINES
DRAFT_LABEL_PREVIEW_CHARS = support_drafts.DRAFT_LABEL_PREVIEW_CHARS
_next_draft_stamp = support_drafts._next_draft_stamp
_cap_discarded = support_drafts._cap_discarded
_save_draft = support_drafts._save_draft
_discard_draft = support_drafts._discard_draft
_undiscard_draft = support_drafts._undiscard_draft
_clear_draft = support_drafts._clear_draft
_draft_versions_left = support_drafts._draft_versions_left
_park_displaced = support_drafts._park_displaced
MAX_EXTRA_CARRY = support_drafts.MAX_EXTRA_CARRY
DRAFT_SOURCES = support_drafts.DRAFT_SOURCES
DRAFT_SOURCE_CODES = support_drafts.DRAFT_SOURCE_CODES
_count_source_fallback = support_drafts._count_source_fallback
_park_both_kinds = support_drafts._park_both_kinds
_form_draft_id = support_drafts._form_draft_id
_draft_preview = support_drafts._draft_preview
_draft_label_preview = support_drafts._draft_label_preview
_draft_label_time = support_drafts._draft_label_time
_flash_restore_focus = support_drafts._flash_restore_focus
_pop_restore_focus = support_drafts._pop_restore_focus
_annotate_draft = support_drafts._annotate_draft
_operator_drafts = support_drafts._operator_drafts
_discarded_drafts = support_drafts._discarded_drafts

# Track EQ notes split: operator notes and reset history
# live in support_notes.py; re-exported here so every
# existing caller is unchanged.
_notes = support_notes._notes
_annotate_notes = support_notes._annotate_notes
_admin_timezone = support_notes._admin_timezone
_reset_entry = support_notes._reset_entry
_source_fallback_stats = support_notes._source_fallback_stats

MAX_SUPPORT_PER_HOUR = 5
MAX_SUBJECT = 120
ADMIN_PAGE_SIZE = 25
USER_PAGE_SIZE = 10
# A thread holds at most this many replies (both sides). Past
# that, the honest path is a fresh message, not a longer thread.
MAX_THREAD_REPLIES = 50
MAX_THREAD_NOTES = support_notes.MAX_THREAD_NOTES

# Pilot success bar from the plan verdict: same contract on 3 or more


def _db():
    return current_app.config["DB_PATH"]


_canonical_connect = dbconn.connect


def _connect(db_path):
    conn = _canonical_connect(db_path, synchronous="FULL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            handled_at TEXT,
            closed_at TEXT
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
            created_at TEXT NOT NULL,
            final INTEGER NOT NULL DEFAULT 0,
            was_final INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    # Internal operator notes: admin surfaces only, never shown
    # to the user and never part of the account export.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_notes (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            author TEXT,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            corrects_note_id INTEGER
        )
        """
    )
    # Close and reopen history (track BH): the final flag is
    # cleared on reopen so a second final can close again, and
    # this table keeps the record of each close and reopen.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_events (
            id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            event TEXT NOT NULL,
            actor TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    # Unsent operator text parked from the stale-thread
    # warning (track BK): server-side, so going back to
    # re-read never loses the words. Track BL keeps several
    # versions per operator, thread, and kind, so two tabs
    # parking different text no longer overwrite each other.
    # Redacted before storage like every support write; never
    # shown to the user or exported. AUTOINCREMENT so a
    # deleted version id is never reused by a later draft
    # that a stale form could then clear by mistake.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operator_user_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            body TEXT NOT NULL,
            final INTEGER NOT NULL DEFAULT 0,
            corrects_note_id INTEGER,
            created_at TEXT NOT NULL,
            discarded_at TEXT,
            source TEXT CHECK (source IS NULL OR source IN
                ('main', 'discarded', 'older', 'preserve',
                 'other', 'also-discarded', 'also-older',
                 'also-preserve', 'also-other'))
        )
        """
    )
    draft_cols = [r[1] for r in conn.execute(
        "PRAGMA table_info(support_drafts)")]
    if "id" not in draft_cols:
        # BK-era table keyed by (operator, message, kind):
        # rebuild with a row id so versions can coexist.
        conn.execute(
            "ALTER TABLE support_drafts"
            " RENAME TO support_drafts_bk")
        conn.execute(
            """
            CREATE TABLE support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL,
                discarded_at TEXT,
                source TEXT CHECK (source IS NULL OR
                    source IN ('main', 'discarded', 'older',
                    'preserve', 'other', 'also-discarded',
                    'also-older', 'also-preserve',
                    'also-other'))
            )
            """
        )
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at)"
            " SELECT operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at"
            " FROM support_drafts_bk")
        conn.execute("DROP TABLE support_drafts_bk")
    # Track BG columns on databases created before them.
    for table, column, ddl in (
        ("support_messages", "closed_at", "TEXT"),
        ("support_replies", "final", "INTEGER NOT NULL DEFAULT 0"),
        ("support_notes", "author", "TEXT"),
        ("support_notes", "corrects_note_id", "INTEGER"),
        ("support_events", "detail", "TEXT"),
        ("support_replies", "was_final",
         "INTEGER NOT NULL DEFAULT 0"),
        ("support_drafts", "discarded_at", "TEXT"),
        ("support_drafts", "source", "TEXT"),
    ):
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(%s)" % table)]
        if column not in cols:
            conn.execute(
                "ALTER TABLE %s ADD COLUMN %s %s" % (table, column, ddl))
    # Track CG: databases created before the main-box
    # source code carry a CHECK list without it, which
    # would reject main-box parks. Rebuild once, keeping
    # every row; databases whose source column arrived by
    # ALTER have no CHECK and need nothing.
    row = conn.execute(
        "SELECT sql FROM sqlite_master"
        " WHERE type='table' AND name='support_drafts'"
    ).fetchone()
    if row and row[0] and "CHECK" in row[0] \
            and "'main'" not in row[0]:
        conn.execute(
            "ALTER TABLE support_drafts"
            " RENAME TO support_drafts_pre_cg")
        conn.execute(
            """
            CREATE TABLE support_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operator_user_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                body TEXT NOT NULL,
                final INTEGER NOT NULL DEFAULT 0,
                corrects_note_id INTEGER,
                created_at TEXT NOT NULL,
                discarded_at TEXT,
                source TEXT CHECK (source IS NULL OR
                    source IN ('main', 'discarded', 'older',
                    'preserve', 'other', 'also-discarded',
                    'also-older', 'also-preserve',
                    'also-other'))
            )
            """)
        conn.execute(
            "INSERT INTO support_drafts"
            " (id, operator_user_id, message_id, kind, body,"
            " final, corrects_note_id, created_at,"
            " discarded_at, source)"
            " SELECT id, operator_user_id, message_id, kind,"
            " body, final, corrects_note_id, created_at,"
            " discarded_at, source"
            " FROM support_drafts_pre_cg")
        conn.execute("DROP TABLE support_drafts_pre_cg")
    # Fallback source counter (track CG): how often a
    # submitted source code was missing or not on the
    # allowlist and fell back to "other". One aggregate
    # row only: no draft text, no submitted code, and no
    # operator identity is stored.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS
            support_source_fallback_counter (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                total INTEGER NOT NULL DEFAULT 0,
                last_at TEXT
            )
        """)
    # Beta terms acceptance (track DP): recorded per account
    # with version, time, and a hashed client address. New
    # web accounts are marked required; accounts that predate
    # the gate have no required row and are grandfathered.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptances (
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL DEFAULT '',
            version INTEGER NOT NULL,
            accepted_at TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            terms_hash TEXT NOT NULL DEFAULT '',
            method TEXT NOT NULL DEFAULT '',
            ua_hash TEXT NOT NULL DEFAULT '', 
            PRIMARY KEY (user_id, version)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS beta_acceptance_required (
            user_id INTEGER PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            required_at TEXT NOT NULL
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


_INJECTION_SHAPED = re.compile(
    r"<\s*(?:script|iframe|svg|img)\b|javascript\s*:|"
    r"ignore\s+(?:all\s+)?previous\s+instructions|"
    r"reveal\s+(?:the\s+)?(?:system\s+prompt|secret)|"
    r"you\s+are\s+now\s+(?:an?\s+)?(?:admin|system)",
    re.I)


def _flag_injection_shaped(db_path, user_id, *texts):
    # Track EB: injection-shaped support text is stored as data
    # (redacted, escaped on render) and flagged in the audit log
    # by surface only, never with the payload itself.
    if any(_INJECTION_SHAPED.search(t or "") for t in texts):
        store.audit_security_event(
            db_path, user_id, "injection_shaped_input", "support")


def _threads(conn, message_ids):
    """Replies grouped by message id, oldest first."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, author, body, created_at, final,"
        " was_final"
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


def _page_args(total, size=ADMIN_PAGE_SIZE):
    """Clamped 1-based page from the query string."""
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        page = 1
    pages = max(1, -(-total // size))
    return min(max(1, page), pages), pages


def _insert_reply_capped(conn, message_id, author, body):
    """Insert a reply only under the cap, atomically.

    One conditional statement, so concurrent user and operator
    replies at the boundary cannot both slip past a
    check-then-insert race. Returns True when inserted.
    """
    cur = conn.execute(
        "INSERT INTO support_replies"
        " (message_id, author, body, created_at)"
        " SELECT ?, ?, ?, ?"
        " WHERE (SELECT COUNT(*) FROM support_replies"
        " WHERE message_id=?) < ?"
        " AND EXISTS (SELECT 1 FROM support_messages"
        " WHERE id=? AND closed_at IS NULL)",
        (message_id, author, redact_secrets(body),
         _now().isoformat(), message_id, MAX_THREAD_REPLIES,
         message_id),
    )
    return cur.rowcount == 1


def _cursor_sig(handled, activity, mid):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-cursor:%d.%d.%d" % (handled, activity, mid)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


def _snapshot_sig(epoch, max_msg, max_reply):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-snap:%d.%d.%d" % (epoch, max_msg, max_reply)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


def _events(conn, message_ids):
    """Close and reopen history grouped by message id."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, event, actor, detail, created_at"
        " FROM support_events WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped


def purge_expired_drafts(db_path, now=None):
    """Delete expired drafts of every operator (track BQ).

    Live versions past DRAFT_MAX_AGE_DAYS and discarded
    versions past the undo window. Run daily by the
    scheduler so rows do not linger until the next admin
    page load. Returns how many rows were deleted; callers
    log the count only, never draft text.
    """
    now = now or _now()
    live_cutoff = (now - datetime.timedelta(
        days=DRAFT_MAX_AGE_DAYS)).isoformat()
    undo_cutoff = (now - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM support_drafts WHERE"
            " (discarded_at IS NULL AND created_at < ?)"
            " OR (discarded_at IS NOT NULL"
            "     AND discarded_at < ?)",
            (live_cutoff, undo_cutoff))
        conn.commit()
        return cur.rowcount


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


RESET_HISTORY_PAGE_SIZE = (
    support_notes.RESET_HISTORY_PAGE_SIZE)


def register(app):
    """Add the support routes with their original pilot.* names."""
    app.add_url_rule("/support", "pilot.support", support,
                     methods=["GET", "POST"])
    app.add_url_rule("/support/<int:message_id>/follow-up",
                     "pilot.support_follow_up", support_follow_up,
                     methods=["POST"])
    import support_inbox

    support_inbox.register_admin(app)


# Track FG inbox split: admin inbox routes and their helpers live
# in support_inbox.py. Re-exported lazily (module __getattr__) so
# existing callers are unchanged and either module can be
# imported first: support_inbox imports shared helpers from here,
# so a top-level import of it here would be a cycle.
_INBOX_NAMES = frozenset({
    "_cursor_arg",
    "_parse_cursor",
    "_parse_snapshot",
    "_make_snapshot",
    "_snapshot_arg",
    "_insert_final_reply",
    "_record_event",
    "_thread_version",
    "_stale_warning",
    "_carry_clear_salt",
    "_admin_back",
    "admin_support",
    "admin_support_reply",
    "admin_support_note",
    "admin_support_note_corrects",
    "admin_support_stale_back",
    "admin_support_draft_discard",
    "admin_support_draft_undiscard",
    "admin_support_draft_restore",
    "admin_support_reopen",
    "admin_support_handled",
    "admin_support_source_fallback_reset",
    "admin_support_source_fallback_resets",
})


def __getattr__(name):
    if name in _INBOX_NAMES:
        import support_inbox

        return getattr(support_inbox, name)
    raise AttributeError(
        f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | _INBOX_NAMES)
