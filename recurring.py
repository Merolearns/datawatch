"""Recurring value: account and API keys, the ingest API, per-dataset
source/webhook/freshness settings, and public share links for runs.

API keys and share tokens are shown once and stored only as SHA-256 hashes.
Source and webhook URLs may carry secrets, so they are never logged and
never rendered back; pages show the host only.
"""

from urllib.parse import urlsplit

from flask import (
    Blueprint,
    g,
    redirect,
    request,
    session,
    url_for,
)


import ingest_account
import recurring_settings as _recurring_settings
import mailer
import monitor
import share_links
import store
import webhook_signing_routes as _webhook_signing_routes
from ingest_account import (  # noqa: F401  (re-exported)
    API_VIOLATION_LIMIT,
    MAX_ACTIVE_KEYS,
    MAX_INGEST_BYTES,
    _account_page,
    _admit_ingest,
    _api_key_from_request,
    _api_too_large,
    _ingest_in_flight,
    _ingest_lock,
    _ingest_response,
    _ingest_slots,
    _json_error,
    _read_ingest,
    _safe_filename,
    _validate_ingest,
    account,
    account_ingest_limiter,
    create_api_key,
    ingest,
    ingest_limiter,
    render_account_page,
    revoke_api_key,
)
from recurring_settings import (  # noqa: F401  (re-exported; patch recurring_settings)
    _TIME_RE,
    _check_public_url,
    _dataset_page_with_error,
    _source_header,
    fetch_now,
    fetch_now_limiter,
    recurring_settings,
)
from recurring_helpers import (  # noqa: F401  (re-exported)
    KeyRateLimiter,
    _CSV_IGNORABLE,
    _csv_safe,
    _db,
    _invalid_attempt,
    _login_required,
    _no_store,
    _now,
    _owned_dataset,
    _owned_run,
)
from share_links import (  # noqa: F401  (re-exported)
    SHARE_EXPIRY_DAYS,
    SHARE_VIOLATION_LIMIT,
    _csv_download,
    _public,
    _share_origin,
    _shared_run,
    _unavailable,
    create_share,
    revoke_share,
    share_download,
    share_page,
    split_rows,
)
from webhook_signing_routes import (  # noqa: F401  (re-exported; patch webhook_signing_routes)
    SIGNING_STEP_UP_POOL,
    _signing_step_up,
    webhook_signing_end_overlap,
    webhook_signing_generate,
    webhook_signing_limiter,
    webhook_signing_revoke,
)

bp = Blueprint("recurring", __name__)
api_bp = Blueprint("recurring_api", __name__, url_prefix="/api")




def _host(url):
    try:
        return urlsplit(url).hostname or "unknown host"
    except ValueError:
        return "unknown host"


# --- Templates helpers: the dataset and run pages include partials that
# read their data through these, so app.py's views stay unchanged. ---


def _webhook_counts_view(dataset_id, owner):
    """Exact dropped and attempted-failed counts, the pause
    resume time in UTC and in the owner's timezone when one is
    set, and the counting-start disclosure inputs (track CK)."""
    summary = store.webhook_delivery_summary(
        _db(), dataset_id, days=7)
    pause_until = monitor.webhook_circuit_resume(
        _db(), dataset_id)
    probe_until = monitor.webhook_circuit_probe_until(
        _db(), dataset_id)
    owner_timezone = owner.get("timezone") if owner else None
    counting_since = summary["counting_since"]
    return {
        "webhook_dropped": summary["dropped"],
        "webhook_attempted_failed": summary["attempted_failed"],
        "webhook_probe_delivered": summary["probe_delivered"],
        "webhook_probe_failed": summary["probe_failed"],
        "webhook_window_start": summary["window_start"],
        # Only disclose while exact counting began inside the
        # shown window; after that the counts cover it fully.
        "webhook_counting_since": (
            counting_since
            if counting_since
            and counting_since > summary["window_start"]
            else None
        ),
        "webhook_pause_until": pause_until,
        "webhook_probe_until": probe_until,
        "webhook_probe_local":
            store.format_timestamp_in_timezone(
                probe_until, owner_timezone),
        "webhook_pause_local": store.format_timestamp_in_timezone(
            pause_until, owner_timezone),
        "owner_timezone": owner_timezone or "",
    }


@bp.app_context_processor
def _partials():
    def recurring_view(dataset_id):
        settings = store.get_dataset_settings(_db(), dataset_id)
        owner = (
            store.get_user_by_id(_db(), session["user_id"])
            if session.get("user_id")
            else None
        )
        signing = store.webhook_signing_status(
            _db(), dataset_id)
        return {
            "email_alerts": bool(settings["email_alerts"]),
            "mail_enabled": mailer.is_enabled(),
            "email_verified": bool(owner and owner.get("email_verified_at")),
            "source_host": _host(settings["source_url"])
            if settings["source_url"]
            else None,
            "source_header_name": settings.get("source_header_name") or "",
            "source_header_host": settings.get("source_header_host"),
            "has_source_header": bool(
                settings.get("source_header_name")
                and settings.get("source_header_value")
            ),
            "webhook_host": _host(settings["webhook_url"])
            if settings["webhook_url"]
            else None,
            "webhook_signing": signing,
            # Shown once, only in the response that
            # generated it; never stored in the session.
            "webhook_signing_secret": g.get(
                "webhook_signing_secret"),
            "webhook_overlap_choice": g.get(
                "webhook_overlap_choice", 86400),
            "webhook_overlap_unusable": g.get(
                "webhook_overlap_unusable", False),
            "webhook_overlap_local": (
                store.format_timestamp_in_timezone(
                    (signing or {}).get("overlap_until"),
                    owner.get("timezone") if owner
                    else None)),
            "freshness_time": settings["freshness_time"] or "",
            "offset": settings["freshness_utc_offset_minutes"],
            "row_pct": settings["row_count_change_pct"],
            "expected_interval_days": settings.get(
                "expected_interval_days"
            ),
            "error": g.get("recurring_error"),
            "webhook_deliveries": store.list_webhook_deliveries(
                _db(), dataset_id, limit=10
            ),
            **_webhook_counts_view(dataset_id, owner),
            "webhook_test": (
                request.args.get("webhook_test")
                if request.args.get("webhook_test")
                in ("ok", "failed", "none", "limited")
                else None
            ),
        }

    def share_view(run_id):
        now = _now().isoformat()
        links = store.list_share_links(_db(), run_id)
        for link in links:
            if link["revoked_at"]:
                link["status"] = "Revoked"
            elif link["expires_at"] <= now:
                link["status"] = "Expired"
            else:
                link["status"] = "Active"
        return {
            "links": links,
            "error": g.get("share_error"),
            "expiry_days": SHARE_EXPIRY_DAYS,
        }

    return {"recurring_view": recurring_view, "share_view": share_view}




ingest_account.register(bp, api_bp)
_recurring_settings.register(bp)





# Test sends are owner-triggered network calls: cap them per dataset.
webhook_test_limiter = KeyRateLimiter(limit=5, window=3600)


@bp.route("/datasets/<int:dataset_id>/webhook-test", methods=["POST"])
@_login_required
def webhook_test(dataset_id):
    dataset = _owned_dataset(dataset_id)
    if webhook_test_limiter.hit(dataset_id):
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "?webhook_test=limited#recurring"
        )
    result = monitor.send_test_webhook(_db(), dataset)
    if result is None:
        outcome = "none"
    elif result["ok"]:
        outcome = "ok"
    else:
        outcome = "failed"
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + f"?webhook_test={outcome}#recurring"
    )


# --- Webhook signing routes (track II: views live in
# webhook_signing_routes.py, registered here in their
# original position) ---

_webhook_signing_routes.register(bp)


# --- Share links (track GG: views live in share_links.py,
# registered here in their original position) ---

share_links.register(bp)
