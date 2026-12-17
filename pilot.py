"""Pilot readiness surfaces (track BA).

In-product support route, beta terms draft page, and the pilot
success dashboard. Support messages stay in the database; no email
dependency. Nothing here sends anything to anyone.
"""

import hashlib
import hmac

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
)

import checker
import support_routes

bp = Blueprint("pilot", __name__)

# Track EL support extraction: the support route group lives in
# support_routes.py; re-exported here so every existing caller is
# unchanged.
MAX_SUPPORT_PER_HOUR = support_routes.MAX_SUPPORT_PER_HOUR
MAX_SUBJECT = support_routes.MAX_SUBJECT
MAX_BODY = support_routes.MAX_BODY
ADMIN_PAGE_SIZE = support_routes.ADMIN_PAGE_SIZE
USER_PAGE_SIZE = support_routes.USER_PAGE_SIZE
MAX_THREAD_REPLIES = support_routes.MAX_THREAD_REPLIES
MAX_THREAD_NOTES = support_routes.MAX_THREAD_NOTES
_db = support_routes._db
_connect = support_routes._connect
_login_required = support_routes._login_required
_admin_required = support_routes._admin_required
_now = support_routes._now
redact_secrets = support_routes.redact_secrets
purge_expired_drafts = support_routes.purge_expired_drafts
support = support_routes.support
support_follow_up = support_routes.support_follow_up
admin_support = support_routes.admin_support
_page_args = support_routes._page_args
_draft_label_preview = support_routes._draft_label_preview
_draft_label_time = support_routes._draft_label_time
_parse_snapshot = support_routes._parse_snapshot
_save_draft = support_routes._save_draft
DRAFT_DISCARDED_CAP = support_routes.DRAFT_DISCARDED_CAP
DRAFT_LABEL_PREVIEW_CHARS = support_routes.DRAFT_LABEL_PREVIEW_CHARS
DRAFT_UNDO_MINUTES = support_routes.DRAFT_UNDO_MINUTES
DRAFT_VERSION_CAP = support_routes.DRAFT_VERSION_CAP
admin_support_draft_discard = support_routes.admin_support_draft_discard
admin_support_draft_restore = support_routes.admin_support_draft_restore
admin_support_draft_undiscard = support_routes.admin_support_draft_undiscard
admin_support_handled = support_routes.admin_support_handled
admin_support_note = support_routes.admin_support_note
admin_support_note_corrects = support_routes.admin_support_note_corrects
admin_support_reopen = support_routes.admin_support_reopen
admin_support_reply = support_routes.admin_support_reply
admin_support_source_fallback_reset = support_routes.admin_support_source_fallback_reset
admin_support_source_fallback_resets = support_routes.admin_support_source_fallback_resets
admin_support_stale_back = support_routes.admin_support_stale_back


# separate deliveries, 1 report forwarded, 1 stated price or paid
# pilot. First milestone: 10 active pilots, 3 hitting repeat.
MILESTONE_ACTIVE_PILOTS = 10
MILESTONE_REPEAT_PILOTS = 3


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
