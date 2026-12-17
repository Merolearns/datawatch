"""Recurring value: account and API keys, the ingest API, per-dataset
source/webhook/freshness settings, and public share links for runs.

API keys and share tokens are shown once and stored only as SHA-256 hashes.
Source and webhook URLs may carry secrets, so they are never logged and
never rendered back; pages show the host only.
"""

import csv
import hashlib
import math
import os
import re
import secrets
import sqlite3
import threading
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    g,
    make_response,
    redirect,
    request,
    session,
    url_for,
)


import auth
import ingest_account
import edge
import engine
import mailer
import monitor
import netguard
import share_links
import store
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

bp = Blueprint("recurring", __name__)
api_bp = Blueprint("recurring_api", __name__, url_prefix="/api")

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _source_header(settings):
    """(name, value) auth header for source fetch, or None.

    Host-bound: a header saved for one source host is never sent to
    another (store.bound_source_header)."""
    return store.bound_source_header(settings)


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



# --- Dataset recurring settings ---


def _dataset_page_with_error(dataset_id, message, status=400):
    g.recurring_error = message
    return current_app.view_functions["dataset_detail"](dataset_id=dataset_id), status


def _check_public_url(url):
    host, _target = netguard.validate_https_url(url)
    netguard.resolve_public_ips(host)


@bp.route("/datasets/<int:dataset_id>/recurring-settings", methods=["POST"])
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


@bp.route("/datasets/<int:dataset_id>/fetch-now", methods=["POST"])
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


# Signing secret generation is owner-triggered; cap it so
# a stuck client cannot rotate in a loop and break the
# receiver (track DA).
webhook_signing_limiter = KeyRateLimiter(limit=10, window=3600)

# Step-up pool for signing changes (track DC): the ops
# re-auth limiter machinery with its own pool, so a
# stolen session alone cannot rotate or revoke a
# signing secret, and signing failures never lock
# admin ops actions.
SIGNING_STEP_UP_POOL = "webhook_signing"


def _signing_step_up(dataset_id, action):
    """Confirm the account password before a signing
    change. Returns None when confirmed, else the
    dataset page with a plain refusal. Reserve before
    verify, heartbeat the lease, confirm failures,
    clear on success: the ops pattern (tracks BY, CA,
    CC, CE) in the signing pool."""
    user = store.get_user_by_id(_db(), session["user_id"])
    if user is None:
        abort(404)
    ip_key = hashlib.sha256(
        ("signing-ip:" + edge.client_ip()).encode(
            "utf-8")).hexdigest()
    pool = SIGNING_STEP_UP_POOL
    # Revoke is exempt from the pool-wide cap (track
    # DC review): a handful of accounts must not lock
    # everyone out of revoking a compromised secret.
    # Per-account and per-address caps still bound
    # password guessing.
    global_cap = action != "webhook_signing_revoke"

    def refuse(message, status, retry_after=None):
        page, _status = _dataset_page_with_error(
            dataset_id, message, status)
        response = make_response(page, status)
        response.headers["Cache-Control"] = "no-store"
        if retry_after:
            response.headers["Retry-After"] = retry_after
        return response

    spray_scope, spray_unlock = \
        store.ops_reauth_spray_locked(
            _db(), ip_key, pool=pool,
            global_cap=global_cap)
    if spray_scope:
        store.audit_ops_reauth_spray_lock(
            _db(), user["id"], action, spray_scope,
            pool=pool, dataset_id=dataset_id)
        where = (
            "from this network address"
            if spray_scope == "ip" else
            "across all accounts")
        return refuse(
            "Too many failed password checks " + where
            + ". Password confirmation for signing "
            "changes is locked until "
            + (spray_unlock
               or "15 minutes from the first failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "signing changes. Your session and signing "
            "in are not affected. Nothing was changed; "
            "check your choices below before "
            "resubmitting once the lock ends.",
            429, retry_after="900")
    if store.ops_reauth_locked(
            _db(), user["id"], pool=pool):
        _count, unlock = \
            store.ops_reauth_failures_in_window(
                _db(), user["id"], pool=pool)
        return refuse(
            "Too many failed or interrupted password "
            "checks. Password confirmation for signing "
            "changes is locked until "
            + (unlock
               or "15 minutes from the first failure")
            + "; attempts during the lock do not "
            "extend it. The limit is shared across "
            "signing changes. Your session and signing "
            "in are not affected. Nothing was changed; "
            "check your choices below before "
            "resubmitting once the lock ends.",
            429, retry_after="900")
    reserved = store.record_ops_reauth_failure(
        _db(), user["id"], ip_key=ip_key, reserve=True,
        pool=pool, global_cap=global_cap)
    if reserved is None:
        spray_scope, _unlock = \
            store.ops_reauth_spray_locked(
                _db(), ip_key, pool=pool,
                global_cap=global_cap)
        if not spray_scope and not \
                store.ops_reauth_locked(
                    _db(), user["id"], pool=pool):
            store.audit_ops_reauth_inflight_refusal(
                _db(), user["id"], action, pool=pool,
                dataset_id=dataset_id)
            scope = store.ops_reauth_inflight_scope(
                _db(), user["id"], ip_key, pool=pool)
            where = {
                "admin": "for your account",
                "ip": "from this network address",
                "global": "across all accounts",
            }.get(scope, "")
            return refuse(
                "Too many password checks are already "
                "in flight"
                + (f" {where}" if where else "")
                + ". This is not a lockout and does "
                "not count toward your password-failure "
                "limit: checks that stop responding "
                "release their slot within 30 seconds. "
                "Nothing was changed; wait half a "
                "minute and resubmit. Your session and "
                "signing in are not affected.",
                429, retry_after="30")
        return refuse(
            "Too many failed or interrupted password "
            "checks. Password confirmation for signing "
            "changes is locked for up to 15 minutes; "
            "attempts during the lock do not extend "
            "it. Your session and signing in are not "
            "affected. Nothing was changed.",
            429, retry_after="900")
    heartbeat_stop = threading.Event()

    def _heartbeat():
        while not heartbeat_stop.wait(10):
            try:
                extended = store.\
                    heartbeat_ops_reauth_reservation(
                        _db(), reserved)
            except sqlite3.Error:
                continue
            if not extended:
                break

    heartbeat_thread = threading.Thread(
        target=_heartbeat, daemon=True)
    heartbeat_thread.start()
    try:
        password_ok = auth.verify_password(
            request.form.get("password", ""),
            user["password_hash"])
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
    if not password_ok:
        store.confirm_ops_reauth_failure(
            _db(), reserved, user_id=user["id"],
            ip_key=ip_key, pool=pool)
        store.audit_ops_reauth_failure(
            _db(), user["id"], action, pool=pool,
            dataset_id=dataset_id)
        failures, _unlock = \
            store.ops_reauth_failures_in_window(
                _db(), user["id"], pool=pool)
        left = max(0, store.OPS_REAUTH_LIMIT - failures)
        return refuse(
            "That password did not match, so nothing "
            "was changed. Check your choices below; "
            "only the password needs typing again. "
            + (f"{left} attempt"
               + ("s" if left != 1 else "")
               + " left before a 15-minute lock."
               if left else
               "That was the last attempt; password "
               "confirmation is now locked for "
               "15 minutes."),
            403)
    store.release_ops_reauth_attempt(_db(), reserved)
    store.reset_ops_reauth_failures(
        _db(), user["id"], before_row_id=reserved,
        pool=pool)
    return None


@bp.route("/datasets/<int:dataset_id>/webhook-signing",
          methods=["POST"])
@_login_required
def webhook_signing_generate(dataset_id):
    _owned_dataset(dataset_id)
    if not os.environ.get("DATAWATCH_SECRET"):
        # A persistent secret encrypted under a
        # per-process key would break on restart;
        # refuse instead of minting a doomed secret.
        return _dataset_page_with_error(
            dataset_id,
            "Webhook signing needs the server secret "
            "configured first. Deliveries stay unsigned "
            "until then.", 503)
    try:
        overlap_seconds = int(
            request.form.get("overlap_seconds", "0"))
    except ValueError:
        overlap_seconds = -1
    if overlap_seconds not in store.SIGNING_OVERLAP_CHOICES:
        return _dataset_page_with_error(
            dataset_id,
            "Choose an overlap window of none, "
            "1 hour, 24 hours, or 7 days. "
            "Nothing was changed.", 400)
    # Keep the chosen window selected if step-up
    # refuses, so a retry cannot silently widen a
    # no-overlap rotation into 24 hours (track DC
    # review).
    g.webhook_overlap_choice = overlap_seconds
    existing = store.webhook_signing_status(
        _db(), dataset_id)
    if existing is not None:
        # Rotation is a step-up action (track DC);
        # first generation has no receiver trust to
        # break and stays one click.
        refused = _signing_step_up(
            dataset_id, "webhook_signing_rotate")
        if refused is not None:
            return refused
    if webhook_signing_limiter.hit(dataset_id):
        return _dataset_page_with_error(
            dataset_id,
            "Too many signing secret changes for this "
            "dataset. Try again later.", 429)
    if (existing is not None and overlap_seconds
            and not existing["usable"]):
        # The old secret cannot sign, so no overlap
        # starts; say so beside the new secret.
        g.webhook_overlap_unusable = True
    raw = "whsec_" + secrets.token_urlsafe(32)
    try:
        store.set_webhook_signing_secret(
            _db(), dataset_id, raw,
            actor_user_id=session["user_id"],
            overlap_seconds=overlap_seconds,
            expected_fingerprint=(
                existing["fingerprint"]
                if existing else None))
    except store.SigningStateChanged:
        return _dataset_page_with_error(
            dataset_id,
            "The signing secret changed while you "
            "were confirming, so nothing was "
            "changed. Reload this page and check "
            "the current fingerprint before "
            "trying again.", 409)
    g.webhook_signing_secret = raw
    resp = current_app.view_functions["dataset_detail"](
        dataset_id=dataset_id)
    if not isinstance(resp, Response):
        resp = Response(resp)
    return _no_store(resp)


@bp.route("/datasets/<int:dataset_id>/webhook-signing"
          "/end-overlap", methods=["POST"])
@_login_required
def webhook_signing_end_overlap(dataset_id):
    _owned_dataset(dataset_id)
    status = store.webhook_signing_status(
        _db(), dataset_id)
    if status is not None and status["overlap_active"]:
        refused = _signing_step_up(
            dataset_id, "webhook_signing_end_overlap")
        if refused is not None:
            return refused
        try:
            store.end_webhook_signing_overlap(
                _db(), dataset_id,
                actor_user_id=session["user_id"],
                expected_overlap_until=(
                    status["overlap_until"]))
        except store.SigningStateChanged:
            return _dataset_page_with_error(
                dataset_id,
                "The signing secret changed while "
                "you were confirming, so nothing "
                "was changed. Reload this page and "
                "check the overlap before trying "
                "again.", 409)
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#recurring")


@bp.route("/datasets/<int:dataset_id>/webhook-signing/revoke",
          methods=["POST"])
@_login_required
def webhook_signing_revoke(dataset_id):
    _owned_dataset(dataset_id)
    existing = store.webhook_signing_status(
        _db(), dataset_id)
    if existing is not None:
        refused = _signing_step_up(
            dataset_id, "webhook_signing_revoke")
        if refused is not None:
            return refused
    try:
        store.revoke_webhook_signing_secret(
            _db(), dataset_id,
            actor_user_id=session["user_id"],
            expected_fingerprint=(
                existing["fingerprint"]
                if existing else None))
    except store.SigningStateChanged:
        return _dataset_page_with_error(
            dataset_id,
            "The signing secret changed while you "
            "were confirming, so nothing was "
            "revoked. Reload this page and check "
            "the current fingerprint before "
            "trying again.", 409)
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + "#recurring")


# --- Share links (track GG: views live in share_links.py,
# registered here in their original position) ---

share_links.register(bp)
