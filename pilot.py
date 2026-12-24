"""Pilot readiness surfaces (track BA).

In-product support route, beta terms draft page, and the pilot
success dashboard. Support messages stay in the database; no email
dependency. Nothing here sends anything to anyone.
"""

from flask import (
    Blueprint,
    redirect,
    render_template,
    request,
    session,
)

import checker
import pilot_acceptance
import pilot_dashboard_routes
import pilot_terms_routes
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

# Track JH pilot dashboard extraction: the pilot success
# dashboard route group lives in pilot_dashboard_routes.py;
# re-exported here so every existing caller is unchanged.
MILESTONE_ACTIVE_PILOTS = pilot_dashboard_routes.MILESTONE_ACTIVE_PILOTS
MILESTONE_REPEAT_PILOTS = pilot_dashboard_routes.MILESTONE_REPEAT_PILOTS
pilot_dashboard = pilot_dashboard_routes.pilot_dashboard
admin_pilots = pilot_dashboard_routes.admin_pilots



# Track KD beta terms extraction: the terms constants,
# archive metadata, fingerprint, and terms pages live in
# pilot_terms_routes.py; re-exported here so every existing
# caller is unchanged.
BETA_TERMS_VERSION = pilot_terms_routes.BETA_TERMS_VERSION
BETA_GATE_CUTOFF = pilot_terms_routes.BETA_GATE_CUTOFF
GRANDFATHER_DEADLINE = pilot_terms_routes.GRANDFATHER_DEADLINE
BETA_TERMS_ARCHIVE = pilot_terms_routes.BETA_TERMS_ARCHIVE
BETA_TERMS_LEGACY_HASH = pilot_terms_routes.BETA_TERMS_LEGACY_HASH
BETA_TERMS_LEGACY_HASHES = pilot_terms_routes.BETA_TERMS_LEGACY_HASHES
_terms_hash = pilot_terms_routes._terms_hash
beta_terms_archive_info = pilot_terms_routes.beta_terms_archive_info
pilot_data_terms = pilot_terms_routes.pilot_data_terms
beta_terms = pilot_terms_routes.beta_terms
beta_terms_archive = pilot_terms_routes.beta_terms_archive

# Track PK beta acceptance extraction: the acceptance core
# (required marker, recording, state, receipt, and the ip
# hash) lives in pilot_acceptance.py. The required marker
# and the ip hash are re-exported identically. The other
# three read this module's terms constants, so they stay
# as thin wrappers passing this module's current globals
# at call time: patching pilot.BETA_TERMS_VERSION (and the
# other terms names) governs exactly as before the split.
mark_beta_acceptance_required = \
    pilot_acceptance.mark_beta_acceptance_required
_ip_hash = pilot_acceptance._ip_hash


def record_beta_acceptance(db_path, user_id, ip_hash,
                           username="", method="accept_page"):
    return pilot_acceptance.record_beta_acceptance(
        db_path, user_id, ip_hash, username, method,
        BETA_TERMS_VERSION=BETA_TERMS_VERSION,
        _terms_hash=_terms_hash)


def beta_acceptance_state(db_path, user_id,
                          username=None, created_at=None,
                          now=None):
    return pilot_acceptance.beta_acceptance_state(
        db_path, user_id, username, created_at, now,
        BETA_TERMS_VERSION=BETA_TERMS_VERSION,
        BETA_GATE_CUTOFF=BETA_GATE_CUTOFF,
        GRANDFATHER_DEADLINE=GRANDFATHER_DEADLINE)


def beta_acceptance_receipt(db_path, user_id, username=None):
    return pilot_acceptance.beta_acceptance_receipt(
        db_path, user_id, username,
        BETA_TERMS_VERSION=BETA_TERMS_VERSION,
        BETA_TERMS_ARCHIVE=BETA_TERMS_ARCHIVE,
        BETA_TERMS_LEGACY_HASHES=BETA_TERMS_LEGACY_HASHES,
        _terms_hash=_terms_hash)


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


pilot_terms_routes.register(bp)

pilot_dashboard_routes.register(bp)


@bp.route("/account-help")
def account_help():
    """Signed-out fallback: recovery and lockout, no email promise."""
    return render_template(
        "account_help.html",
        canonical_url=checker.public_base() + "/account-help",
    )
