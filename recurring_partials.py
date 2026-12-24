"""Template partials for the dataset and run pages (track PO).

The dataset and run pages include partials that read their data
through the two context functions built here, so app.py's views
stay unchanged. This leaf is the canonical patch target for
``_host``, ``_webhook_counts_view`` and ``_partials``; recurring
re-exports all three names identically and registers the context
processor through :func:`register` at the original position.
Rebinding a moved name on recurring does not affect the closures
built here, which resolve their collaborators through this
module's own imports.
"""

from urllib.parse import urlsplit

from flask import g, request, session

import mailer
import monitor
import store
from recurring_helpers import _db, _now
from share_links import SHARE_EXPIRY_DAYS


def _host(url):
    try:
        return urlsplit(url).hostname or "unknown host"
    except ValueError:
        return "unknown host"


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


def register(bp):
    bp.app_context_processor(_partials)
