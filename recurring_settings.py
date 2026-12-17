"""Per-dataset recurring settings and manual source fetch (track HF).

Extracted verbatim from recurring.py. Patch target for the moved
names (including fetch_now_limiter) is this module,
recurring_settings; recurring re-exports them identically and
registers the routes in their original position.
"""

import csv
import math
import re

from flask import current_app, g, redirect, request, session, url_for

import engine
import mailer
import monitor
import netguard
import store
from recurring_helpers import KeyRateLimiter, _db, _login_required, _owned_dataset

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _source_header(settings):
    """(name, value) auth header for source fetch, or None.

    Host-bound: a header saved for one source host is never sent to
    another (store.bound_source_header)."""
    return store.bound_source_header(settings)



# --- Dataset recurring settings ---


def _dataset_page_with_error(dataset_id, message, status=400):
    g.recurring_error = message
    return current_app.view_functions["dataset_detail"](dataset_id=dataset_id), status


def _check_public_url(url):
    host, _target = netguard.validate_https_url(url)
    netguard.resolve_public_ips(host)


@_login_required
def recurring_settings(dataset_id):
    _owned_dataset(dataset_id)
    form = request.form
    settings = store.get_dataset_settings(_db(), dataset_id)
    old_webhook_url = settings.get("webhook_url")

    # URL fields are write-only: blank keeps the saved value, a new value
    # replaces it, and the clear box removes it.
    for field, label in (("source_url", "Source URL"), ("webhook_url", "Webhook URL")):
        new_value = (form.get(field) or "").strip()
        if form.get(f"{field}_clear") == "on":
            settings[field] = None
        elif new_value:
            try:
                _check_public_url(new_value)
            except netguard.NetGuardError as exc:
                return _dataset_page_with_error(dataset_id, f"{label}: {exc}")
            settings[field] = new_value

    # Optional source auth header: name from an allowlist, value
    # write-only like the URLs (blank keeps, clear removes). Choosing
    # "none" removes both. The value is never rendered back.
    #
    # The header is bound to the source host it was saved with. A
    # value entered in this save binds to the final source host. A
    # kept value whose bound host no longer matches the final source
    # host (host changed, URL cleared, or never bound) is cleared, so
    # a key saved for one host is never sent to another; re-entering
    # the value in the same save is how it moves to a new host.
    header_name = (form.get("source_header_name") or "").strip()
    header_value = form.get("source_header_value") or ""
    header_reentered = False
    if form.get("source_header_clear") == "on" or header_name == "":
        if form.get("source_header_clear") == "on":
            settings["source_header_name"] = None
            settings["source_header_value"] = None
            settings["source_header_host"] = None
        elif "source_header_name" in form and header_name == "":
            settings["source_header_name"] = None
            settings["source_header_value"] = None
            settings["source_header_host"] = None
    elif header_name not in store.SOURCE_HEADER_NAMES:
        return _dataset_page_with_error(
            dataset_id, "Source header name is not allowed."
        )
    else:
        settings["source_header_name"] = header_name
        if header_value:
            if len(header_value) > store.SOURCE_HEADER_VALUE_MAX or any(
                ord(ch) < 32 or ord(ch) == 127 for ch in header_value
            ):
                return _dataset_page_with_error(
                    dataset_id,
                    "Source header value is too long or contains "
                    "control characters.",
                )
            settings["source_header_value"] = header_value
            header_reentered = True
        elif not settings.get("source_header_value"):
            return _dataset_page_with_error(
                dataset_id,
                "Enter the source header value, or choose no header.",
            )
    if settings.get("source_header_value"):
        final_host = store.source_url_host(settings.get("source_url"))
        if header_reentered:
            settings["source_header_host"] = final_host
        elif settings.get("source_header_host") != final_host:
            settings["source_header_name"] = None
            settings["source_header_value"] = None
            settings["source_header_host"] = None

    freshness_time = (form.get("freshness_time") or "").strip()
    if freshness_time and not _TIME_RE.match(freshness_time):
        return _dataset_page_with_error(
            dataset_id, "Delivery deadline must be HH:MM (24-hour)."
        )
    settings["freshness_time"] = freshness_time or None

    offset_raw = (form.get("freshness_utc_offset_minutes") or "").strip()
    settings["freshness_utc_offset_minutes"] = None
    if offset_raw:
        try:
            offset = int(offset_raw)
        except ValueError:
            offset = None
        if offset is None or not -720 <= offset <= 840:
            return _dataset_page_with_error(
                dataset_id, "UTC offset must be whole minutes from -720 to 840."
            )
        settings["freshness_utc_offset_minutes"] = offset

    interval_raw = (
        form.get("expected_interval_days") or ""
    ).strip()
    settings["expected_interval_days"] = None
    if interval_raw:
        try:
            interval_days = int(interval_raw)
        except ValueError:
            interval_days = 0
        if not 1 <= interval_days <= store.MAX_EXPECTED_INTERVAL_DAYS:
            return _dataset_page_with_error(
                dataset_id,
                "Expected interval must be whole days from 1 "
                f"to {store.MAX_EXPECTED_INTERVAL_DAYS}, or "
                "blank.",
            )
        settings["expected_interval_days"] = interval_days

    pct_raw = (form.get("row_count_change_pct") or "").strip()
    settings["row_count_change_pct"] = None
    if pct_raw:
        try:
            pct = float(pct_raw)
        except ValueError:
            pct = math.nan
        if not 0 <= pct <= 1000:
            return _dataset_page_with_error(
                dataset_id, "Row count change must be a number from 0 to 1000."
            )
        settings["row_count_change_pct"] = pct

    # Email alerts are value-locked: they can only turn on with a real
    # mail transport and a verified owner address. A disabled checkbox
    # is not submitted, so an existing opt-in is kept (not silently
    # cleared) while the owner is temporarily ineligible.
    owner = store.get_user_by_id(_db(), session["user_id"])
    email_eligible = mailer.is_enabled() and bool(
        owner and owner.get("email_verified_at")
    )
    if form.get("email_alerts") == "on":
        if not email_eligible and not settings["email_alerts"]:
            return _dataset_page_with_error(
                dataset_id,
                "Email alerts need email sending enabled and a verified "
                "email address on your account first.",
            )
        settings["email_alerts"] = 1
    elif not (settings["email_alerts"] and not email_eligible):
        settings["email_alerts"] = 0

    # Owner timezone (track CK): account-wide, edited here beside
    # the pause banner it affects. Absent field keeps the saved
    # value; blank clears it back to UTC-only display. A name
    # zoneinfo does not know is an error, never a silent UTC.
    timezone_present = "owner_timezone" in form
    timezone_value = (form.get("owner_timezone") or "").strip()
    if timezone_present and timezone_value and not (
        store.valid_timezone_name(timezone_value)
    ):
        return _dataset_page_with_error(
            dataset_id,
            "Timezone must be an IANA name such as "
            "America/Los_Angeles, or blank for UTC.",
        )

    store.upsert_dataset_settings(_db(), dataset_id, settings)
    if timezone_present:
        store.set_user_timezone(
            _db(), session["user_id"], timezone_value or None)
    if settings.get("webhook_url") != old_webhook_url:
        # A new endpoint does not inherit the old one's
        # circuit-breaker pause.
        monitor.reset_webhook_circuit(_db(), dataset_id)
    return redirect(url_for("dataset_detail", dataset_id=dataset_id))


# Manual fetches are owner-triggered outbound calls plus a full
# validation. Concurrency was already capped; this hourly cap stops
# a stuck client or script from hammering a source (track CF).
fetch_now_limiter = KeyRateLimiter(limit=30, window=3600)


@_login_required
def fetch_now(dataset_id):
    dataset = _owned_dataset(dataset_id)
    settings = store.get_dataset_settings(_db(), dataset_id)
    source_url = settings["source_url"]
    if not source_url:
        return _dataset_page_with_error(dataset_id, "Set a source URL first.")
    if fetch_now_limiter.hit(f"{_db()}:{dataset['user_id']}"):
        return _dataset_page_with_error(
            dataset_id,
            "Too many manual fetches this hour. "
            "Scheduled checks still run.",
            429,
        )
    with monitor.fetch_slot(dataset["user_id"]) as admitted:
        if not admitted:
            return _dataset_page_with_error(
                dataset_id, "Too many fetches are in progress. Try again shortly.", 429
            )
        try:
            body, content_type = netguard.fetch_https_file(
                source_url, extra_header=_source_header(settings)
            )
            text, table_bytes, filename, kind, encoding = (
                monitor.fetched_file(body, content_type)
            )
            run_id, _result = monitor.execute_run(
                _db(), dataset, text, filename, source="url",
                xlsx_bytes=table_bytes if kind == "xlsx" else None,
                json_bytes=table_bytes if kind in ("json", "ndjson") else None,
                source_encoding=encoding,
            )
        except netguard.NetGuardError as exc:
            return _dataset_page_with_error(dataset_id, f"Fetch failed: {exc}")
        except engine.ValidationBusy as exc:
            return _dataset_page_with_error(dataset_id, str(exc), 429)
        except (ValueError, csv.Error) as exc:
            return _dataset_page_with_error(
                dataset_id, f"Could not parse the fetched file: {exc}"
            )
        return redirect(url_for("run_detail", run_id=run_id))


def register(bp):
    bp.add_url_rule(
        "/datasets/<int:dataset_id>/recurring-settings",
        endpoint="recurring_settings",
        view_func=recurring_settings, methods=["POST"])
    bp.add_url_rule(
        "/datasets/<int:dataset_id>/fetch-now",
        endpoint="fetch_now", view_func=fetch_now,
        methods=["POST"])
