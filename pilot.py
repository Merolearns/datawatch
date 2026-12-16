"""Pilot readiness surfaces (track BA).

In-product support route, beta terms draft page, and the pilot
success dashboard. Support messages stay in the database; no email
dependency. Nothing here sends anything to anyone.
"""

import datetime
import functools
import hashlib
import json
import hmac
import re
import secrets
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
USER_PAGE_SIZE = 10
# A thread holds at most this many replies (both sides). Past
# that, the honest path is a fresh message, not a longer thread.
MAX_THREAD_REPLIES = 50
MAX_THREAD_NOTES = 100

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

# Bump when beta terms change materially; accounts marked
# required must re-accept before creating another dataset.
BETA_TERMS_VERSION = 2
# Accounts created on or after the cutoff are never
# grandfathered, even if the required marker is missing:
# absence of a row must fail closed, not exempt.
BETA_GATE_CUTOFF = "2026-12-15"
# Grandfathered accounts must accept by this date before
# creating or feeding another dataset.
GRANDFATHER_DEADLINE = "2027-01-15"

# Archived beta terms (track DV): every published version keeps
# an exact-wording page so an acceptance record can point at
# what was shown. Add a row here and a template when the
# version bumps; never edit an archived template wording.
BETA_TERMS_ARCHIVE = {
    1: {"date": "December 13, 2026",
        "template": "beta_terms_v1.html",
        # Golden hash of the archived page wording; a test
        # pins it so an accidental edit cannot rewrite
        # history silently.
        "hash": "66698e05e7a99fe443cce47a7b6038d7785508964"
                "a37080d4e2ac85090082e80"},
    2: {"date": "December 15, 2026",
        # Frozen snapshot, not the live template: a future
        # version edit must not rewrite version 2 history.
        "template": "beta_terms_v2.html",
        # Acceptance fingerprint for this version (beta
        # terms, pilot data terms, acceptance page).
        "hash": "c5392b10a12c2d81725ebdcd1d9bf90cff5180ecb"
                "f75ef6e1845c8e4fa7c7432"},
}
# Acceptance fingerprint recorded before track DV added the
# archive links and reference-code note to the current terms
# page. Substantive wording did not change, so a receipt
# carrying this hash is not "terms changed".
BETA_TERMS_LEGACY_HASH = (
    "81180be8e9eddd629246ac4a76a7c11d95de73a7831604029e"
    "769a7499977401")
# Track DY added a display-only past-deadline note to the
# acceptance page; substantive terms wording unchanged, so
# receipts carrying the pre-DY fingerprint are equivalent.
# Equivalence record (append-only, exact pair, version 2
# only, never transitive): pre-DY 64d6d859... equals DY
# c5392b10... because the only diff is the conditional
# past-deadline display note. A future display edit needs
# its own recorded pair; do not chain equivalence.
BETA_TERMS_LEGACY_HASHES = (
    BETA_TERMS_LEGACY_HASH,
    "64d6d8590094fc1c6fe8becc34b8411ce1ee73e46"
    "d7c1052cb0726b548dbbd36",
)


def mark_beta_acceptance_required(db_path, user_id,
                                  username=""):
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO beta_acceptance_required"
            " (user_id, username, required_at)"
            " VALUES (?, ?, ?)",
            (user_id, username, _now().isoformat()),
        )
        conn.commit()


def _terms_hash():
    import os
    digest = hashlib.sha256()
    base = os.path.join(os.path.dirname(__file__), "templates")
    for name in ("beta_terms.html", "pilot_data_terms.html",
                 "beta_accept.html"):
        try:
            with open(os.path.join(base, name), "rb") as fh:
                digest.update(fh.read())
        except OSError:
            digest.update(name.encode())
    return digest.hexdigest()


def beta_terms_archive_info(version):
    """Archive metadata for one version, or None if unknown.

    The current version fingerprint is the acceptance
    fingerprint (beta terms, pilot data terms, acceptance
    page), so it matches a receipt for that version. Older
    versions predate acceptance recording; their fingerprint
    covers the archived page wording only, and the page says
    so plainly.
    """
    entry = BETA_TERMS_ARCHIVE.get(version)
    if entry is None:
        return None
    if entry.get("hash"):
        digest = entry["hash"]
    elif version == BETA_TERMS_VERSION:
        digest = _terms_hash()
    else:
        import os
        path = os.path.join(
            os.path.dirname(__file__), "templates",
            entry["template"])
        try:
            with open(path, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            digest = ""
    return {
        "version": version,
        "date": entry["date"],
        "template": entry["template"],
        "hash": digest,
        "hash_short": digest[:12],
        "is_current": version == BETA_TERMS_VERSION,
        "url": "/beta-terms/v%d" % version,
    }


def record_beta_acceptance(db_path, user_id, ip_hash,
                           username="", method="accept_page"):
    ua = request.headers.get("User-Agent", "") \
        if request else ""
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO beta_acceptances"
            " (user_id, username, version, accepted_at,"
            " ip_hash, terms_hash, method, ua_hash)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, BETA_TERMS_VERSION,
             _now().isoformat(), ip_hash, _terms_hash(),
             method,
             hashlib.sha256(ua.encode()).hexdigest()),
        )
        conn.commit()


def beta_acceptance_state(db_path, user_id,
                          username=None, created_at=None,
                          now=None):
    """required: gate applies. accepted: current version on
    record. grandfathered: predates the gate, notice only."""
    with _connect(db_path) as conn:
        # Username binding: a deleted account id can be
        # reused, and the new account must not inherit the
        # old acceptance or requirement.
        required = conn.execute(
            "SELECT 1 FROM beta_acceptance_required"
            " WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)",
            (user_id, username, username),
        ).fetchone() is not None
        row = conn.execute(
            "SELECT MAX(version) FROM beta_acceptances"
            " WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)",
            (user_id, username, username),
        ).fetchone()
    accepted_version = row[0] if row else None
    accepted = bool(accepted_version is not None
                    and accepted_version >= BETA_TERMS_VERSION)
    post_cutoff = bool(created_at
                       and str(created_at)[:10]
                       >= BETA_GATE_CUTOFF)
    today = (now or _now()).date().isoformat() \
        if hasattr(now or _now(), "date") else str(now)[:10]
    past_deadline = today >= GRANDFATHER_DEADLINE
    from datetime import date as _date
    try:
        days_until = (_date.fromisoformat(GRANDFATHER_DEADLINE)
                      - _date.fromisoformat(today)).days
    except ValueError:
        days_until = None
    # Reminder escalation for grandfathered accounts: plain
    # notice, then firmer wording at 14, 7, and 1 days out.
    if past_deadline:
        reminder_level = "past"
    elif days_until is not None and days_until <= 1:
        reminder_level = "1"
    elif days_until is not None and days_until <= 7:
        reminder_level = "7"
    elif days_until is not None and days_until <= 14:
        reminder_level = "14"
    else:
        reminder_level = "notice"
    grandfathered = not required and not post_cutoff \
        and not accepted
    blocked = (required or post_cutoff
               or (grandfathered and past_deadline)) \
        and not accepted
    return {
        "required": required or post_cutoff,
        "accepted": accepted,
        "grandfathered": grandfathered,
        "blocked": blocked,
        "version": BETA_TERMS_VERSION,
        "deadline": GRANDFATHER_DEADLINE,
        "past_deadline": past_deadline,
        "days_until_deadline": days_until,
        "reminder_level": reminder_level,
        # Materiality: an older acceptance on record means
        # the terms changed since this account accepted.
        "previous_version": accepted_version,
        "terms_changed": bool(
            accepted_version is not None
            and accepted_version < BETA_TERMS_VERSION),
    }


def beta_acceptance_receipt(db_path, user_id, username=None):
    """Latest acceptance on record, disclosed fields only:
    version, date, method, short terms hash. Never the IP
    or user-agent hashes. None when nothing accepted."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT version, accepted_at, method, terms_hash"
            " FROM beta_acceptances WHERE user_id = ?"
            " AND (? IS NULL OR username = ?)"
            " ORDER BY version DESC LIMIT 1",
            (user_id, username, username),
        ).fetchone()
    if row is None:
        return None
    return {
        "version": row[0],
        "accepted_at": row[1],
        "accepted_date": str(row[1])[:10],
        "method": row[2] or "accept_page",
        "terms_hash_short": (row[3] or "")[:12],
        # Exact archived wording accepted, when that version
        # is archived; None for a version with no archive page
        # so the receipt never links somewhere wrong.
        "archive_url": ("/beta-terms/v%d" % row[0]
                        if row[0] in BETA_TERMS_ARCHIVE
                        else None),
        "current_version": BETA_TERMS_VERSION,
        # Changed if version moved or wording hash differs
        # from what was accepted (edit without a bump).
        "terms_changed": bool(
            row[0] < BETA_TERMS_VERSION
            or (row[3] and row[3] != _terms_hash()
                and row[3] not in BETA_TERMS_LEGACY_HASHES)),
    }


def _ip_hash():
    import edge
    ip = edge.client_ip() or ""
    secret = str(current_app.secret_key or "beta-accept")
    return hmac.new(
        secret.encode(), ("beta-accept:" + ip).encode(),
        hashlib.sha256).hexdigest()


@bp.route("/beta-accept", methods=["GET", "POST"])
@_login_required
def beta_accept():
    state = beta_acceptance_state(
        _db(), session["user_id"],
        session.get("username"))
    next_path = request.values.get("next", "/datasets/new")
    if next_path not in ("/datasets/new", "/datasets/sample",
                         "/"):
        next_path = "/datasets/new"
    if request.method == "POST":
        if (request.form.get("accept_beta") != "1"
                or request.form.get("accept_limits") != "1"):
            return render_template(
                "beta_accept.html", state=state,
                next_path=next_path,
                error="Tick both boxes to accept the beta terms "
                      "and pilot data terms, then continue.",
            ), 400
        record_beta_acceptance(
            _db(), session["user_id"], _ip_hash(),
            session.get("username") or "")
        pending = checker.claim_pending_contract(
            _db(), session["user_id"])
        return redirect(pending or next_path)
    return render_template(
        "beta_accept.html", state=state, next_path=next_path)


@bp.route("/pilot-data-terms")
def pilot_data_terms():
    from flask import make_response
    resp = make_response(render_template(
        "pilot_data_terms.html",
        canonical_url=checker.public_base()
        + "/pilot-data-terms",
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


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


def _notes(conn, message_ids):
    """Operator notes grouped by message id, oldest first."""
    grouped = {mid: [] for mid in message_ids}
    if not message_ids:
        return grouped
    marks = ",".join("?" for _ in message_ids)
    for row in conn.execute(
        "SELECT id, message_id, author, body, created_at,"
        " corrects_note_id"
        " FROM support_notes WHERE message_id IN (%s)"
        " ORDER BY id" % marks,
        tuple(message_ids),
    ):
        grouped[row["message_id"]].append(dict(row))
    return grouped


def _annotate_notes(notes):
    """Correction chains with a current-truth pointer (BK).

    Notes linked by corrects_note_id form a tree rooted at
    the original note. A note nobody corrected is the
    current version of its branch; a corrected note is
    superseded. Branching corrections each keep their own
    current note, because two corrections of one note may
    fix different errors and neither silently replaces the
    other. Standalone notes get no label. Mutates the note
    dicts in place.
    """
    by_id = {n["id"]: n for n in notes}

    def root_of(note):
        seen = set()
        cur = note
        while cur["corrects_note_id"] in by_id \
                and cur["id"] not in seen:
            seen.add(cur["id"])
            cur = by_id[cur["corrects_note_id"]]
        return cur["id"]

    trees = {}
    for n in notes:
        n["corrected_by"] = []
        trees.setdefault(root_of(n), []).append(n)
    for n in notes:
        target = by_id.get(n["corrects_note_id"])
        if target is not None:
            target["corrected_by"].append(n["id"])
    for root_id, tree in trees.items():
        chain = sorted(n["id"] for n in tree)
        current_ids = [n["id"] for n in tree
                       if not n["corrected_by"]] \
            if len(chain) > 1 else []
        latest = max(tree, key=lambda n: n["id"])
        for n in tree:
            n["chain_latest_author"] = latest["author"]
            n["chain_latest_at"] = latest["created_at"]
            n["chain_root"] = root_id
            n["chain_ids"] = chain
            n["chain_current_ids"] = current_ids
            n["is_current"] = n["id"] in current_ids
            n["is_superseded"] = bool(n["corrected_by"])


def _cursor_sig(handled, activity, mid):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-cursor:%d.%d.%d" % (handled, activity, mid)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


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


def _snapshot_sig(epoch, max_msg, max_reply):
    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        ("support-snap:%d.%d.%d" % (epoch, max_msg, max_reply)
         ).encode(),
        hashlib.sha256,
    ).hexdigest()[:32]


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

DRAFT_MAX_AGE_DAYS = 7
# Versions kept per operator, thread, and kind (track BL):
# enough for a few tabs, bounded so parking cannot grow the
# table without limit. Oldest versions drop first.
DRAFT_VERSION_CAP = 5
# A discarded version stays recoverable this long (track
# BM), then it is deleted for good.
DRAFT_UNDO_MINUTES = 10
# Discarded versions kept per operator, thread, and kind
# inside the undo window; older discards purge first, so
# park/discard cycles cannot accumulate without limit.
DRAFT_DISCARDED_CAP = 5
# Older versions list a short preview, not the full body,
# so five versions cannot make the admin page endless.
DRAFT_PREVIEW_CHARS = 200
DRAFT_PREVIEW_LINES = 2
# Accessible-name preview for restore buttons (track DE):
# first words only, so the name stays short enough to
# hear while still telling same-minute versions apart.
DRAFT_LABEL_PREVIEW_CHARS = 60


def _next_draft_stamp(conn, operator_user_id, message_id, kind):
    """Timestamp strictly newer than the group's newest.

    Ordering is created_at then id, so an undo of an old
    row landing in the same instant as a fresh park could
    lose the tie to the newer id and not be the restored
    version. A monotonic stamp makes the last action the
    newest, deterministically.
    """
    now = _now()
    row = conn.execute(
        "SELECT MAX(created_at) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if row and row[0]:
        try:
            latest = datetime.datetime.fromisoformat(row[0])
        except ValueError:
            latest = None
        if latest is not None and latest >= now:
            now = latest + datetime.timedelta(microseconds=1)
    return now.isoformat()


def _cap_discarded(conn, operator_user_id, message_id, kind):
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NOT NULL"
        "  ORDER BY discarded_at DESC, id DESC LIMIT ?)",
        (operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_DISCARDED_CAP),
    )


def _save_draft(conn, operator_user_id, message_id, kind, body,
                final=False, corrects_note_id=None, source=None):
    """Park one draft version atomically (tracks BL, BM).

    Parking text that differs from the newest live version
    keeps both, so two tabs no longer overwrite each other.
    Re-parking identical text only refreshes its timestamp.
    Versions past the cap drop oldest first. The compare,
    insert, and cap eviction run in one BEGIN IMMEDIATE
    transaction, so simultaneous parks from two tabs cannot
    both pass the compare (duplicating identical text) or
    both insert past the cap. Returns how many oldest
    versions the cap evicted, so the caller can say so.
    The caller still commits.
    """
    body = redact_secrets(body)
    final_flag = 1 if final else 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE discarded_at IS NOT NULL AND discarded_at < ?",
        ((_now() - datetime.timedelta(
            minutes=DRAFT_UNDO_MINUTES)).isoformat(),))
    newest = conn.execute(
        "SELECT id, body, final, corrects_note_id, source"
        " FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (operator_user_id, message_id, kind),
    ).fetchone()
    if newest is not None and newest["body"] == body \
            and newest["final"] == final_flag \
            and newest["corrects_note_id"] == corrects_note_id:
        # A rescued copy of the newest text still records
        # where it was rescued from, once (track CD). A
        # main-box re-park never relabels a legacy version
        # that has no recorded source (track CG): its
        # origin stays honestly unrecorded.
        conn.execute(
            "UPDATE support_drafts SET created_at=?,"
            " source=COALESCE(source, ?) WHERE id=?",
            (_next_draft_stamp(conn, operator_user_id,
                               message_id, kind),
             None if source == "main" else source,
             newest["id"]))
        return 0
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, final,"
        " corrects_note_id, created_at, source)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (operator_user_id, message_id, kind, body, final_flag,
         corrects_note_id,
         _next_draft_stamp(conn, operator_user_id,
                           message_id, kind), source),
    )
    # Evicted versions are not deleted outright: they move
    # to the discarded state, so the operator can undo the
    # eviction inside the same window as a discard.
    cur = conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL"
        "  ORDER BY created_at DESC, id DESC LIMIT ?)",
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return evicted


def _discard_draft(conn, operator_user_id, message_id, kind,
                   draft_id=None):
    """Discard one live version, recoverably (track BM).

    The row is marked discarded instead of deleted, so the
    operator can undo from the admin page for
    DRAFT_UNDO_MINUTES; after that it is purged. Discard
    names its version; a pre-versioning form names only the
    thread and kind, so the newest live version goes.
    Returns True when a version was discarded.
    """
    if draft_id is not None:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (_now().isoformat(), draft_id, operator_user_id,
             message_id, kind),
        )
    else:
        cur = conn.execute(
            "UPDATE support_drafts SET discarded_at=?"
            " WHERE id = (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (_now().isoformat(), operator_user_id,
             message_id, kind),
        )
    if cur.rowcount == 1:
        _cap_discarded(conn, operator_user_id, message_id, kind)
        return True
    return False


def _undiscard_draft(conn, operator_user_id, message_id, kind,
                     draft_id):
    """Undo a discard inside the window (track BM).

    The version comes back live with a refreshed timestamp,
    so it is the one restored into the form and its expiry
    restarts. The cap still holds: versions past it drop
    oldest first. Returns (restored, evicted, expired); a
    version past the undo window is deleted and reported
    expired, so the operator hears which happened.
    """
    if draft_id is None:
        return False, 0, False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT discarded_at FROM support_drafts"
        " WHERE id=? AND operator_user_id=?"
        " AND message_id=? AND kind=?"
        " AND discarded_at IS NOT NULL",
        (draft_id, operator_user_id, message_id, kind),
    ).fetchone()
    if row is None:
        return False, 0, False
    cutoff = (_now() - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    if row["discarded_at"] < cutoff:
        conn.execute(
            "DELETE FROM support_drafts WHERE id=?", (draft_id,))
        return False, 0, True
    cur = conn.execute(
        "UPDATE support_drafts"
        " SET discarded_at=NULL, created_at=?"
        " WHERE id=? AND discarded_at IS NOT NULL"
        " AND discarded_at >= ?",
        (_next_draft_stamp(conn, operator_user_id,
                           message_id, kind), draft_id, cutoff),
    )
    if cur.rowcount != 1:
        return False, 0, True
    # Evicted versions are not deleted outright: they move
    # to the discarded state, so the operator can undo the
    # eviction inside the same window as a discard.
    cur = conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL"
        " AND id NOT IN (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL"
        "  ORDER BY created_at DESC, id DESC LIMIT ?)",
        (_now().isoformat(), operator_user_id, message_id, kind,
         operator_user_id, message_id, kind,
         DRAFT_VERSION_CAP),
    )
    evicted = cur.rowcount
    if evicted:
        _cap_discarded(conn, operator_user_id, message_id, kind)
    return True, evicted, False


def _clear_draft(conn, operator_user_id, message_id, kind,
                 draft_id=None, posted_body=None):
    """Clear one draft version (track BL).

    Posting clears only the version that was restored into
    the form, never a newer version parked from another tab
    meanwhile. A form rendered before versioning carries no
    draft id; it clears a version only when its body matches
    what was posted, so an unseen parked version survives.
    Discarded versions waiting out their undo window are
    never touched here; explicit discard is _discard_draft.
    """
    if draft_id is not None:
        conn.execute(
            "DELETE FROM support_drafts"
            " WHERE id=? AND operator_user_id=?"
            " AND message_id=? AND kind=?"
            " AND discarded_at IS NULL",
            (draft_id, operator_user_id, message_id, kind),
        )
        return
    if posted_body is None:
        # No draft id and no posted body: the newest live
        # version goes.
        conn.execute(
            "DELETE FROM support_drafts WHERE id ="
            " (SELECT id FROM support_drafts"
            "  WHERE operator_user_id=? AND message_id=?"
            "  AND kind=? AND discarded_at IS NULL"
            "  ORDER BY created_at DESC, id DESC LIMIT 1)",
            (operator_user_id, message_id, kind),
        )
        return
    conn.execute(
        "DELETE FROM support_drafts WHERE id ="
        " (SELECT id FROM support_drafts"
        "  WHERE operator_user_id=? AND message_id=? AND kind=?"
        "  AND discarded_at IS NULL AND body=?"
        "  ORDER BY created_at DESC, id DESC LIMIT 1)",
        (operator_user_id, message_id, kind,
         redact_secrets(posted_body)),
    )


def _draft_versions_left(conn, operator_user_id, message_id,
                         kind):
    return conn.execute(
        "SELECT COUNT(*) FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL",
        (operator_user_id, message_id, kind),
    ).fetchone()[0]


def _park_displaced(conn, operator_user_id, message_id, kind,
                    current_body, source=None):
    """Park unsaved form text before restore/undo (track BQ).

    Restoring a version replaces what the form shows, so
    text typed but never parked would be lost on reload.
    When the current text differs from every stored live
    version it is parked first, so nothing typed is lost.
    Returns (state, evicted): state is "parked", "kept"
    when the text already matches a stored version, or
    None when there was no text.
    """
    body = (current_body or "").strip()[:MAX_BODY]
    if not body:
        return None, 0
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    redacted = redact_secrets(body)
    live = [r[0] for r in conn.execute(
        "SELECT body FROM support_drafts"
        " WHERE operator_user_id=? AND message_id=? AND kind=?"
        " AND discarded_at IS NULL",
        (operator_user_id, message_id, kind))]
    if redacted in live:
        # Already stored: still note the rescue source on
        # a version that has none, so the list can say
        # where the text also turned up (track CD).
        if source and source != "main":
            # The also-found note may replace a plain
            # main-box label: it says more. It never
            # replaces a rescue label already recorded.
            conn.execute(
                "UPDATE support_drafts SET source=?"
                " WHERE operator_user_id=? AND message_id=?"
                " AND kind=? AND body=?"
                " AND (source IS NULL OR source='main')"
                " AND discarded_at IS NULL",
                ("also-" + source, operator_user_id,
                 message_id, kind, redacted))
        return "kept", 0
    evicted = _save_draft(
        conn, operator_user_id, message_id, kind, body,
        source=source)
    return "parked", evicted


# Distinct pastes rescued from other sections ride as
# extra fields (track CB). The page has at most a handful
# of preserve fields per kind; cap what one submit can
# park so a crafted form cannot evict real versions in
# bulk.
MAX_EXTRA_CARRY = 3
# Where a rescued extra paste came from (track CD): the
# browser names the section, the server only accepts
# these codes and renders its own wording, so a crafted
# form cannot put arbitrary text in the version list.
DRAFT_SOURCES = {
    # Main-box text parked on restore, undo, or the
    # stale-thread go-back (track CG). The kind is named
    # at render time; see _annotate_draft.
    "main": "Parked from the main box.",
    "discarded": "Rescued from the discarded versions"
                 " section.",
    "older": "Rescued from the older versions section.",
    "preserve": "Rescued from the keep-text box in"
                " this section.",
    "other": "Rescued from another part of this page.",
    # A rescued paste identical to a stored version
    # creates no duplicate; the label says the text was
    # also found there, not that the version came from
    # there (track CD review).
    "also-discarded": "Also found in the discarded"
                      " versions section; no duplicate"
                      " was created.",
    "also-older": "Also found in the older versions"
                  " section; no duplicate was created.",
    "also-preserve": "Also found in the keep-text box"
                     " in this section; no duplicate"
                     " was created.",
    "also-other": "Also found in another part of this"
                  " page; no duplicate was created.",
}


# Codes a form may submit (track CG): the also-found
# codes are server-derived only, so a crafted form
# naming one falls back like any other unknown code.
DRAFT_SOURCE_CODES = frozenset(
    ("main", "discarded", "older", "preserve", "other"))


def _count_source_fallback(conn):
    """Count one fallback to the "other" source (track CG).

    Aggregate only: no text, submitted code, or operator
    is stored, so the counter can never leak what a
    crafted or buggy form sent.
    """
    conn.execute(
        "INSERT INTO support_source_fallback_counter"
        " (id, total, last_at) VALUES (1, 1, ?)"
        " ON CONFLICT(id) DO UPDATE SET"
        " total = total + 1, last_at = excluded.last_at",
        (_now().isoformat(),))


def _admin_timezone(conn):
    """The signed-in admin's timezone name, or None (CO).

    Reset times stay stated in UTC; when the admin has
    set a timezone on their account, the local time is
    shown beside it so the history reads in their day.
    """
    row = conn.execute(
        "SELECT timezone FROM users WHERE id = ?",
        (session.get("user_id"),)).fetchone()
    name = row[0] if row else None
    return name if store.valid_timezone_name(name or "") \
        else None


def _reset_entry(created_at, metadata_json, username,
                 tz_name=None):
    """One fallback reset for display, aggregate only."""
    try:
        previous_total = json.loads(
            metadata_json or "{}").get("previous_total")
    except ValueError:
        previous_total = None
    if not isinstance(previous_total, int) or \
            isinstance(previous_total, bool):
        previous_total = None
    return {
        "at": (created_at or "")[:16].replace("T", " "),
        "at_local": store.format_timestamp_in_timezone(
            created_at, tz_name),
        "tz_name": tz_name if tz_name else "",
        "previous_total": previous_total,
        "actor": username or "a former admin",
    }


def _source_fallback_stats(conn, tz_name=None):
    row = conn.execute(
        "SELECT total, last_at FROM"
        " support_source_fallback_counter WHERE id=1"
    ).fetchone()
    total, last = (0, "") if row is None else (
        row[0], (row[1] or "")[:16].replace("T", " "))
    # Reset history (tracks CH/CM): a fresh count means
    # little without knowing when the baseline was
    # cleared and what it held, so recent audit entries
    # are read back for display, newest first. The
    # history shows even at a zero count, or a reset
    # would erase its own context. Aggregate only: time,
    # cleared count, and who reset it, never any text or
    # submitted code (none is stored).
    history = []
    for created_at, metadata_json, username in conn.execute(
            "SELECT a.created_at, a.metadata_json,"
            " u.username FROM audit_log a"
            " LEFT JOIN users u ON u.id = a.actor_user_id"
            " WHERE a.event_type ="
            " 'support_source_fallback_reset'"
            " ORDER BY a.id DESC LIMIT 5"):
        history.append(_reset_entry(
            created_at, metadata_json, username, tz_name))
    last_reset = history[0]["at"] if history else ""
    last_reset_total = (
        history[0]["previous_total"] if history else None)
    return total, last, last_reset, last_reset_total, history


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


def _park_both_kinds(conn, operator_user_id, message_id, kind):
    """Park unsaved text from both boxes (track BU).

    Restoring or undoing one kind reloads the page, so
    unsaved text in the other kind box would be lost too.
    The form carries current_body for the restored kind and
    other_body for the other kind. Distinct pastes left in
    other sections ride as extra_current_body and
    extra_other_body fields and park as their own versions
    (track CB), so two different texts for one kind both
    survive. Returns (displaced, already, evicted):
    displaced is None, the one kind parked, or "both" when
    both kinds had unsaved text.
    """
    other = "note" if kind == "reply" else "reply"
    states = {}
    evicted = 0
    extra_parked = 0
    for park_kind, field in ((kind, "current_body"),
                             (other, "other_body")):
        # Extras park first, main text last, so eviction
        # at the version cap cannot drop the operator's
        # most current text within the same submit; a
        # main text whose stored match was evicted by an
        # extra simply parks as a new version.
        extras = request.form.getlist(
            "extra_" + field)[:MAX_EXTRA_CARRY]
        extra_sources = request.form.getlist(
            "extra_" + field + "_source")[:MAX_EXTRA_CARRY]
        bodies = extras + [request.form.get(field, "")]
        kind_states = []
        for index, body in enumerate(bodies):
            if index < len(extras):
                code = (extra_sources[index]
                        if index < len(extra_sources) else "")
                if len(code) <= 32 and \
                        code in DRAFT_SOURCE_CODES:
                    source = code
                else:
                    # Missing or unknown code: the paste
                    # still parks as "other", and the
                    # fallback is counted (track CG) so a
                    # broken client is visible, not silent.
                    source = "other"
                    if body.strip():
                        _count_source_fallback(conn)
            else:
                # Main text: the browser names where it
                # came from when the box was empty and a
                # preserve paste won the field. No field
                # at all is the no-JavaScript form, whose
                # text is main-box text by instruction.
                code = request.form.get(field + "_source")
                if code is None:
                    source = "main"
                elif len(code) <= 32 and \
                        code in DRAFT_SOURCE_CODES:
                    source = code
                else:
                    source = "other"
                    if body.strip():
                        _count_source_fallback(conn)
            state, body_evicted = _park_displaced(
                conn, operator_user_id, message_id,
                park_kind, body, source=source)
            kind_states.append(state)
            evicted += body_evicted
            if index < len(extras) and state == "parked":
                extra_parked += 1
        # One kind can park several distinct texts; it
        # counts as parked if any was new, kept only when
        # every text already matched a stored version.
        if "parked" in kind_states:
            states[park_kind] = "parked"
        elif "kept" in kind_states:
            states[park_kind] = "kept"
        else:
            states[park_kind] = None
    parked = [k for k in (kind, other)
              if states[k] == "parked"]
    kept = [k for k in (kind, other)
            if states[k] == "kept"]
    displaced = "both" if len(parked) == 2 else (
        parked[0] if parked else None)
    already = "both" if len(kept) == 2 else (
        kept[0] if kept else None)
    return displaced, already, evicted, extra_parked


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


def _form_draft_id():
    raw = request.form.get("draft_id", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def _draft_preview(body):
    """First lines of a version, for list display (track BM)."""
    lines = body.splitlines() or [body]
    preview = "\n".join(lines[:DRAFT_PREVIEW_LINES])
    if len(preview) > DRAFT_PREVIEW_CHARS:
        preview = preview[:DRAFT_PREVIEW_CHARS].rstrip()
    truncated = preview != body
    if truncated:
        preview += " ..."
    return preview, truncated


def _draft_label_preview(body):
    """First words of a version for its restore name.

    Whitespace collapses to single spaces and the result
    is capped, so a long or multi-line draft cannot make
    an endless accessible name (track DE). Escaping is
    the template's job (Jinja autoescape).
    """
    cleaned = "".join(
        ch for ch in (body or "")
        if ch.isprintable() or ch.isspace())
    # Bidi overrides can spoof an accessible name;
    # drop them and other format controls.
    cleaned = "".join(
        ch for ch in cleaned
        if ch not in "\u202a\u202b\u202c\u202d\u202e"
        "\u2066\u2067\u2068\u2069\ufeff")
    words = cleaned.split()
    if not words:
        return "(empty version)"
    preview = ""
    for word in words:
        candidate = word if not preview else (
            preview + " " + word)
        if len(candidate) > DRAFT_LABEL_PREVIEW_CHARS:
            break
        preview = candidate
    if not preview:
        preview = words[0][:DRAFT_LABEL_PREVIEW_CHARS]
    if preview != " ".join(words):
        preview += " ..."
    return preview


def _draft_label_time(created_at):
    """Parked time for a restore name, normalized UTC.

    Stored stamps are UTC ISO, but a legacy or offset
    stamp must not be silently mislabeled UTC, so parse
    and convert; unparseable values say so plainly
    instead of garbling (track DE review).
    """
    try:
        parked = datetime.datetime.fromisoformat(
            str(created_at))
    except (TypeError, ValueError):
        return "time not recorded"
    if parked.tzinfo is None:
        parked = parked.replace(
            tzinfo=datetime.timezone.utc)
    return parked.astimezone(
        datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC")


def _flash_restore_focus(message_id, kind, draft_id, body):
    """One-time focus target after a restore (track DK).

    The restore reload used to drop keyboard focus at the
    page top, far from the box that changed. The flash
    lives in the signed session and is popped by the next
    admin page render, so an ordinary load or a crafted
    link can never steal focus: only the operator own
    restore POST sets it, and a refresh does not repeat
    it. The preview names the version for the status
    announcement beside the restored box.
    """
    nonce = secrets.token_urlsafe(16)
    session["support_restore_focus"] = {
        "message_id": message_id,
        "kind": kind,
        "draft_id": draft_id,
        "preview": _draft_label_preview(body),
        "nonce": nonce,
        "at": _now().isoformat(),
    }
    return nonce


def _pop_restore_focus(nonce, drafts_by_message):
    """Consume the restore flash only on its own load.

    The redirect carries a single-use nonce, so another
    tab refreshing the admin page cannot consume the
    flash or steal focus mid-typing. The flash must be
    recent and its draft must still be the current
    version for that conversation and kind; a version
    since sent, discarded, or replaced earns no false
    restored announcement (track DK review).
    """
    flash = session.get("support_restore_focus")
    if not isinstance(flash, dict):
        return None
    try:
        age = (_now() - datetime.datetime.fromisoformat(
            str(flash.get("at")))).total_seconds()
    except (TypeError, ValueError):
        age = None
    if age is None or age < 0 or age > 120:
        session.pop("support_restore_focus", None)
        return None
    if not nonce or not hmac.compare_digest(
            str(flash.get("nonce") or ""), nonce):
        return None
    session.pop("support_restore_focus", None)
    if flash.get("kind") not in ("reply", "note"):
        return None
    if not isinstance(flash.get("message_id"), int):
        return None
    if not isinstance(flash.get("draft_id"), int):
        return None
    if not isinstance(flash.get("preview"), str):
        return None
    current = drafts_by_message.get(
        flash["message_id"], {}).get(flash["kind"])
    if current is None or \
            current["id"] != flash["draft_id"]:
        return None
    return flash


def _annotate_draft(d):
    try:
        parked = datetime.datetime.fromisoformat(
            d["created_at"])
        d["expires"] = (parked + datetime.timedelta(
            days=DRAFT_MAX_AGE_DAYS)).date().isoformat()
    except ValueError:
        d["expires"] = ""
    d["preview"], d["preview_truncated"] = _draft_preview(
        d["body"])
    d["label_preview"] = _draft_label_preview(d["body"])
    d["label_time"] = _draft_label_time(d["created_at"])
    if d.get("source") == "main":
        d["source_label"] = (
            "Parked from the main " + d.get("kind", "")
            + " box.")
    elif d.get("source"):
        d["source_label"] = DRAFT_SOURCES.get(
            d["source"], "")
    else:
        # Legacy versions predate source labels (track
        # CG): say the source was not recorded instead
        # of implying one.
        d["source_label"] = (
            "Source not recorded: parked before source"
            " labels existed.")
    return d


def _operator_drafts(conn, operator_user_id):
    """Live draft versions, newest first per thread and kind.

    Expired versions are dropped. The first entry for each
    (message, kind) is the version restored into the form;
    the rest are older versions the operator can pick.
    Discarded versions are not live and never listed here.
    """
    cutoff = (_now() - datetime.timedelta(
        days=DRAFT_MAX_AGE_DAYS)).isoformat()
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE created_at < ? AND discarded_at IS NULL",
        (cutoff,))
    drafts = [dict(r) for r in conn.execute(
        "SELECT d.id, d.message_id, d.kind, d.body, d.final,"
        " d.corrects_note_id, d.created_at, d.source,"
        " COALESCE(m.subject, '') AS subject"
        " FROM support_drafts d"
        " LEFT JOIN support_messages m"
        " ON m.id = d.message_id"
        " WHERE d.operator_user_id=?"
        " AND d.discarded_at IS NULL"
        " ORDER BY d.message_id, d.kind,"
        " d.created_at DESC, d.id DESC",
        (operator_user_id,))]
    return [_annotate_draft(d) for d in drafts]


def _discarded_drafts(conn, operator_user_id):
    """Discarded versions still inside the undo window.

    Older ones are purged for good. Newest discard first.
    """
    cutoff = (_now() - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    conn.execute(
        "DELETE FROM support_drafts"
        " WHERE discarded_at IS NOT NULL AND discarded_at < ?",
        (cutoff,))
    drafts = [dict(r) for r in conn.execute(
        "SELECT d.id, d.message_id, d.kind, d.body, d.final,"
        " d.corrects_note_id, d.created_at, d.discarded_at,"
        " d.source, m.subject AS subject"
        " FROM support_drafts d"
        " JOIN support_messages m ON m.id = d.message_id"
        " WHERE d.operator_user_id=?"
        " AND d.discarded_at IS NOT NULL"
        " ORDER BY d.discarded_at DESC, d.id DESC",
        (operator_user_id,))]
    for d in drafts:
        _annotate_draft(d)
        try:
            gone = datetime.datetime.fromisoformat(
                d["discarded_at"]) + datetime.timedelta(
                    minutes=DRAFT_UNDO_MINUTES)
            d["undo_until"] = gone.strftime("%H:%M UTC")
            remaining = gone - _now()
            minutes = int(remaining.total_seconds() // 60)
            if remaining.total_seconds() > 0 and minutes < 1:
                d["undo_remaining"] = "less than a minute"
            elif minutes == 1:
                d["undo_remaining"] = "about 1 minute"
            else:
                d["undo_remaining"] = (
                    f"about {max(minutes, 0)} minutes")
        except ValueError:
            d["undo_until"] = ""
            d["undo_remaining"] = ""
    return drafts


@bp.route("/support", methods=["GET", "POST"])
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


@bp.route("/support/<int:message_id>/follow-up", methods=["POST"])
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


@bp.route("/admin/support")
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


@bp.route("/admin/support/<int:message_id>/reply", methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/note", methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/note/<int:note_id>/corrects",
          methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/stale-back",
          methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/draft-discard",
          methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/draft-undiscard",
          methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/draft-restore",
          methods=["POST"])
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


@bp.route("/admin/support/<int:message_id>/reopen", methods=["POST"])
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
    return _admin_back(done="handled")


@bp.route("/admin/support/source-fallback-reset",
          methods=["POST"])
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


RESET_HISTORY_PAGE_SIZE = 25


@bp.route("/admin/support/source-fallback-resets")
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


@bp.route("/beta-terms")
def beta_terms():
    # Draft pending owner and attorney review: keep it out of
    # search indexes until it is final, so nobody relies on a
    # draft found through search. It stays linked in-product.
    from flask import make_response

    resp = make_response(render_template(
        "beta_terms.html",
        canonical_url=checker.public_base() + "/beta-terms",
        archive=beta_terms_archive_info(BETA_TERMS_VERSION),
    ))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@bp.route("/beta-terms/v<int:version>")
def beta_terms_archive(version):
    # Exact past wording (track DV), noindex like the current
    # draft. Unknown versions are a plain 404: no archive page
    # is invented for a version that never existed.
    from flask import make_response

    info = beta_terms_archive_info(version)
    if info is None:
        abort(404)
    resp = make_response(render_template(
        info["template"],
        canonical_url=checker.public_base() + info["url"],
        archive=info,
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
