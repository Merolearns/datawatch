"""Recurring value: account and API keys, the ingest API, per-dataset
source/webhook/freshness settings, and public share links for runs.

API keys and share tokens are shown once and stored only as SHA-256 hashes.
Source and webhook URLs may carry secrets, so they are never logged and
never rendered back; pages show the host only.
"""

import collections
import csv
import datetime
import functools
import hashlib
import io
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import regex

import auth
import checker
import edge
import engine
import mailer
import monitor
import netguard
import print_identity
import store

bp = Blueprint("recurring", __name__)
api_bp = Blueprint("recurring_api", __name__, url_prefix="/api")

MAX_ACTIVE_KEYS = 10
MAX_INGEST_BYTES = 5 * 1024 * 1024
API_VIOLATION_LIMIT = 100
SHARE_VIOLATION_LIMIT = 200
SHARE_EXPIRY_DAYS = (1, 7, 30, 90)
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _db():
    return current_app.config["DB_PATH"]


def _login_required(view):
    # Same behavior as app.login_required; app.py imports this module, so
    # importing it back would be circular.
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def _owned_dataset(dataset_id):
    dataset = store.get_dataset(_db(), dataset_id)
    if dataset is None or dataset["user_id"] != session["user_id"]:
        abort(404)
    return dataset


def _owned_run(run_id):
    run = store.get_run(_db(), run_id)
    if run is None:
        abort(404)
    _owned_dataset(run["dataset_id"])
    return run


_CSV_IGNORABLE = regex.compile(r"[\p{White_Space}\p{Cc}\p{Cf}\p{Default_Ignorable_Code_Point}]")


def _csv_safe(value):
    if isinstance(value, str):
        for char in unicodedata.normalize("NFKC", value):
            if char in "=+-@\t\r\n\v\f":
                return "'" + value
            if not _CSV_IGNORABLE.fullmatch(char):
                break
    return value


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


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


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Pragma"] = "no-cache"
    return resp


# --- Account and API keys ---


def render_account_page(new_key=None, error=None, message=None, status=200):
    """The one account page: identity, usage, API keys, password, export,
    delete. trust.py renders through here too, so every path supplies the
    full template context and the no-store headers."""
    user_id = session["user_id"]
    import pilot as _pilot
    receipt = _pilot.beta_acceptance_receipt(
        _db(), user_id, session.get("username"))
    resp = Response(
        render_template(
            "account.html",
            user=store.get_user_by_id(_db(), user_id),
            workspace=store.get_personal_workspace(_db(), user_id),
            usage=store.usage_counts(_db(), user_id),
            keys=store.list_api_keys(_db(), user_id),
            new_key=new_key,
            error=error,
            message=message,
            max_keys=MAX_ACTIVE_KEYS,
            mail_enabled=mailer.is_enabled(),
            beta_receipt=receipt,
        ),
        status=status,
    )
    return _no_store(resp)


_account_page = render_account_page


@bp.route("/account")
@_login_required
def account():
    return _account_page()


@bp.route("/account/api-keys", methods=["POST"])
@_login_required
def create_api_key():
    name = (request.form.get("name") or "").strip()
    if not name or len(name) > 60:
        return _account_page(
            error="Give the key a name of 1 to 60 characters.", status=400
        )
    raw_key = "dw_live_" + secrets.token_urlsafe(32)
    if (
        store.create_api_key(_db(), session["user_id"], name, raw_key, MAX_ACTIVE_KEYS)
        is None
    ):
        return _account_page(
            error=f"You already have {MAX_ACTIVE_KEYS} active keys. Revoke one first.",
            status=400,
        )
    return _account_page(new_key={"name": name, "value": raw_key})


@bp.route("/account/api-keys/<int:key_id>/revoke", methods=["POST"])
@_login_required
def revoke_api_key(key_id):
    if not store.revoke_api_key(_db(), key_id, session["user_id"]):
        abort(404)
    return redirect(url_for("recurring.account"))


# --- Ingest API ---


class KeyRateLimiter:
    """Sliding one-hour window per API key, in memory.

    shortcut: per-process state, sound only with the single gunicorn worker
    the Dockerfile runs; move to a shared store if workers are added.
    """

    def __init__(self, limit=60, window=3600, max_tracked=10000):
        self.limit, self.window, self.max_tracked = limit, window, max_tracked
        self._hits = {}
        self._lock = threading.Lock()

    def hit(self, key_id, now=None):
        """Record a request. Returns None if allowed, else seconds to wait."""
        with self._lock:
            now = time.monotonic() if now is None else now
            hits = self._hits.get(key_id)
            if hits is None:
                if len(self._hits) >= self.max_tracked:
                    oldest_expiry = min(
                        tracked[-1] + self.window for tracked in self._hits.values()
                    )
                    if oldest_expiry > now:
                        return max(1, math.ceil(oldest_expiry - now))
                    self._hits = {
                        ident: tracked for ident, tracked in self._hits.items()
                        if tracked[-1] > now - self.window
                    }
                hits = self._hits[key_id] = collections.deque()
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(1, math.ceil(hits[0] + self.window - now))
            hits.append(now)
            return None


ingest_limiter = KeyRateLimiter()
account_ingest_limiter = KeyRateLimiter(limit=120)
_ingest_slots = threading.BoundedSemaphore(2)
_ingest_in_flight = {}
_ingest_lock = threading.Lock()


def _invalid_attempt(kind):
    limit = current_app.config.get("INVALID_TOKEN_LIMIT", 60)
    window = current_app.config.get("INVALID_TOKEN_WINDOW", 900)
    limiter = current_app.extensions.setdefault(
        f"invalid_{kind}_limiter", KeyRateLimiter(limit=limit, window=window, max_tracked=1)
    )
    return limiter.hit(kind)


def _json_error(message, status, **headers):
    resp = jsonify({"error": message})
    resp.status_code = status
    resp.headers.update(headers)
    return resp


@api_bp.errorhandler(413)
def _api_too_large(_error):
    return _json_error("Body is larger than the 5 MB limit.", 413)


def _api_key_from_request():
    header = request.headers.get("Authorization", "")
    if header[:7].lower() == "bearer ":
        return header[7:].strip()
    return request.headers.get("X-API-Key", "").strip()


def _safe_filename(name, default="api-upload.csv"):
    name = re.split(r"[\\/]", name or "")[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]", "", name).strip(" .")[:100]
    return name or default


@api_bp.route("/datasets/<int:dataset_id>/ingest", methods=["POST"])
def ingest(dataset_id):
    unauthorized = {"WWW-Authenticate": "Bearer"}
    raw_key = _api_key_from_request()
    key = store.authenticate_api_key(_db(), raw_key) if raw_key else None
    if key is None:
        retry_after = _invalid_attempt("api")
        if retry_after:
            return _json_error("Too many invalid API key attempts.", 429,
                               **{"Retry-After": str(retry_after)})
        message = "Invalid or revoked API key." if raw_key else "Missing API key."
        return _json_error(message, 401, **unauthorized)
    retry_after = ingest_limiter.hit(key["id"])
    if retry_after:
        return _json_error(
            "Rate limit reached (60 requests per hour per key).",
            429,
            **{"Retry-After": str(retry_after)},
        )
    retry_after = account_ingest_limiter.hit(key["user_id"])
    if retry_after:
        return _json_error(
            "Rate limit reached (120 requests per hour per account).",
            429,
            **{"Retry-After": str(retry_after)},
        )
    dataset = store.get_dataset(_db(), dataset_id)
    if dataset is None or dataset["user_id"] != key["user_id"]:
        return _json_error("Dataset not found.", 404)
    # Beta acceptance gate (track DP): machine-readable
    # refusal, never an HTML redirect an API client could
    # misread as success.
    import pilot as _pilot
    _owner = store.get_user_by_id(_db(), key["user_id"]) or {}
    if _pilot.beta_acceptance_state(
            _db(), key["user_id"], _owner.get("username"),
            created_at=_owner.get("created_at"))["blocked"]:
        return _json_error(
            "Beta terms acceptance required before feeding "
            "a dataset. Sign in and accept at /beta-accept.",
            403)

    request_key = request.headers.get("Idempotency-Key")
    if request_key is not None and not 1 <= len(request_key) <= 200:
        return _json_error("Idempotency-Key must be 1 to 200 characters.", 400)
    scope = (_db(), key["user_id"], dataset_id, request_key) if request_key is not None else None
    return _read_ingest(dataset, key["id"], scope)

def _read_ingest(dataset, key_id, scope):
    # Only multipart bodies are parsed as forms; anything else (including
    # curl's default form content type) is read as a raw file. CSV, XLSX,
    # JSON, and NDJSON are accepted: content decides, with the declared
    # content type or filename as the fallback signal, and a file
    # declared as one format whose content is not that format is refused.
    upload = None
    if request.mimetype == "multipart/form-data":
        upload = request.files.get("file") or request.files.get("csv_file")
        if upload is None:
            return _json_error(
                "Send the CSV, XLSX, JSON, or NDJSON as a 'file' or "
                "'csv_file' part.", 400
            )
    if upload is not None:
        data = upload.read(MAX_INGEST_BYTES + 1)
        declared_xlsx = (
            (upload.filename or "").lower().endswith(".xlsx")
            or upload.mimetype == engine.XLSX_CONTENT_TYPE
        )
        declared_json = (
            (upload.filename or "").lower().endswith((".json", ".ndjson"))
            or upload.mimetype in engine.JSON_CONTENT_TYPES
        )
        declared_csv = (
            (upload.filename or "").lower().endswith(".csv")
            or upload.mimetype in ("text/csv", "application/csv")
        )
        raw_name = upload.filename
    else:
        data = request.get_data(cache=False)
        declared_xlsx = (
            request.mimetype == engine.XLSX_CONTENT_TYPE
            or (request.headers.get("X-Filename") or "").lower().endswith(".xlsx")
        )
        declared_json = (
            request.mimetype in engine.JSON_CONTENT_TYPES
            or (request.headers.get("X-Filename") or "").lower().endswith(
                (".json", ".ndjson")
            )
        )
        declared_csv = (
            request.mimetype in ("text/csv", "application/csv")
            or (request.headers.get("X-Filename") or "").lower().endswith(".csv")
        )
        raw_name = request.headers.get("X-Filename")
    if len(data) > MAX_INGEST_BYTES:
        return _json_error("Body is larger than the 5 MB limit.", 413)
    is_xlsx = engine.is_xlsx_bytes(data)
    if declared_xlsx and not is_xlsx:
        return _json_error("That file is not a valid XLSX workbook.", 400)
    # Declared CSV beats the JSON sniff, mirroring fetched_file.
    json_kind = (
        None if is_xlsx or (declared_csv and not declared_json)
        else engine.sniff_json_kind(data)
    )
    if declared_json and json_kind is None:
        return _json_error(
            "That file is not valid JSON. Send a JSON array of objects "
            "or NDJSON (one object per line).",
            400,
        )
    default_name = (
        "api-upload.xlsx" if is_xlsx
        else "api-upload.ndjson" if json_kind == "ndjson"
        else "api-upload.json" if json_kind == "json"
        else "api-upload.csv"
    )
    filename = _safe_filename(raw_name, default=default_name)
    # Hash the exact file bytes (including any BOM) and the effective
    # stored filename. The multipart envelope has no effect on the run.
    payload_hash = hashlib.sha256(filename.encode("ascii") + b"\0" + data).hexdigest()
    if scope is None:
        return _admit_ingest(dataset, key_id, data, filename, None, payload_hash, is_xlsx, json_kind)
    with _ingest_lock:
        if scope in _ingest_in_flight:
            if _ingest_in_flight[scope] != payload_hash:
                return _json_error("This Idempotency-Key is bound to a different payload.", 409)
            return _json_error("An ingest with this Idempotency-Key is in progress.", 409)
        _ingest_in_flight[scope] = payload_hash
    try:
        replay = store.get_ingest_replay(_db(), scope[1:])
        if replay is not None:
            stored_hash, response = replay
            if stored_hash is None:
                # Pre-migration replays cannot prove payload identity.
                return _json_error("This legacy Idempotency-Key cannot be verified. Use a new key.", 409)
            if stored_hash != payload_hash:
                return _json_error("This Idempotency-Key is bound to a different payload.", 409)
            store.touch_api_key(_db(), key_id)
            return jsonify(response), 201, {"Idempotency-Replayed": "true"}
        return _admit_ingest(dataset, key_id, data, filename, scope[1:], payload_hash, is_xlsx, json_kind)
    finally:
        with _ingest_lock:
            del _ingest_in_flight[scope]


def _admit_ingest(dataset, key_id, data, filename, scope, payload_hash, is_xlsx, json_kind=None):
    if not _ingest_slots.acquire(blocking=False):
        return _json_error("Ingest is busy. Try again shortly.", 429, **{"Retry-After": "1"})
    try:
        return _validate_ingest(dataset, key_id, data, filename, scope, payload_hash, is_xlsx, json_kind)
    finally:
        _ingest_slots.release()


def _validate_ingest(dataset, key_id, data, filename, scope, payload_hash, is_xlsx, json_kind=None):
    response = None

    def on_save(conn, run_id, result):
        nonlocal response
        # Previous-run aggregates are already committed, so reading them
        # on a second connection inside the save transaction is safe and
        # the diff rides along in the stored idempotency replay.
        previous = store.previous_run_summary(_db(), dataset["id"], run_id)
        response = _ingest_response(dataset["id"], run_id, result, previous)
        if scope is not None:
            store.save_ingest_replay(conn, scope, run_id, response, payload_hash)

    try:
        if is_xlsx:
            monitor.execute_run(
                _db(), dataset, None, filename, source="api",
                on_save=on_save, xlsx_bytes=data,
            )
        elif json_kind is not None:
            monitor.execute_run(
                _db(), dataset, None, filename, source="api",
                on_save=on_save, json_bytes=data,
            )
        else:
            text, encoding = engine.decode_text_bytes(data)
            monitor.execute_run(
                _db(), dataset, text, filename, source="api",
                on_save=on_save, source_encoding=encoding,
            )
    except UnicodeDecodeError:
        return _json_error("CSV must be UTF-8 text.", 400)
    except engine.ValidationBusy as exc:
        return _json_error(str(exc), 429, **{"Retry-After": "1"})
    except (ValueError, csv.Error) as exc:
        kind = (
            "XLSX file" if is_xlsx
            else "JSON file" if json_kind is not None
            else "CSV"
        )
        return _json_error(f"Could not validate the {kind}: {exc}", 400)
    store.touch_api_key(_db(), key_id)
    return jsonify(response), 201


def _ingest_response(dataset_id, run_id, result, previous=None):
    violations = result["violations"]
    report_path = url_for("run_detail", run_id=run_id)
    return {
        "run_id": run_id,
        "dataset_id": dataset_id,
        "score": result["score"],
        "passed": result["summary"]["errors"] == 0,
        "errors": result["summary"]["errors"],
        "warnings": result["summary"]["warnings"],
        "acknowledged_warnings": result.get("acknowledged_warnings", 0),
        "acknowledgement_excess_warnings": result.get(
            "acknowledgement_excess_warnings", 0
        ),
        "acknowledgement_aggregate_excess_warnings": result.get(
            "acknowledgement_aggregate_excess_warnings", 0
        ),
        "acknowledgement_deviation_excess_warnings": result.get(
            "acknowledgement_deviation_excess_warnings", 0
        ),
        "acknowledgement_aggregate_cap": result.get(
            "acknowledgement_aggregate_cap"
        ),
        "acknowledgement_aggregate_deviation_excess_warnings": (
            result.get(
                "acknowledgement_aggregate_deviation_excess_warnings",
                0,
            )
        ),
        "acknowledgement_aggregate_deviation_cap": result.get(
            "acknowledgement_aggregate_deviation_cap"
        ),
        "acknowledgement_provisional_excess_warnings": result.get(
            "acknowledgement_provisional_excess_warnings", 0
        ),
        "acknowledgement_excess_reasons": result.get(
            "acknowledgement_excess_reasons", {}
        ),
        "acknowledgement_guard_reasons": result.get(
            "acknowledgement_guard_reasons", {}
        ),
        "total_rows": result["total_rows"],
        "checks_run": result["checks_run"],
        "violations_summary": result["violations_summary"],
        "violations_total": result["violations_total"],
        "violations_stored": len(violations),
        "violations": violations[:API_VIOLATION_LIMIT],
        # True if the response omits any violations, even when storage has all.
        "violations_truncated": result["violations_total"] > API_VIOLATION_LIMIT,
        "violations_storage_truncated": result["violations_truncated"],
        # Change versus the previous completed run of this dataset, from
        # exact aggregates; null on the first run.
        "diff": engine.run_diff(result, previous),
        # Duplicate delivery: normalized content identical to the
        # previous delivery. A warning, not an error; score unchanged.
        # Idempotent replays return the stored response and never set
        # this on a fresh run.
        "duplicate": bool(result.get("duplicate_of_run_id")),
        "duplicate_of_run_id": result.get("duplicate_of_run_id"),
        # Contract columns that arrived under a header alias:
        # {contract column: header name in the file}.
        "column_sources": result.get("column_sources", {}),
        # How the delivery arrived: delimiter/format and any
        # decimal-comma normalization applied.
        "source_info": result.get("source_info"),
        "report_url": monitor.public_origin() + report_path,
    }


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


# --- Share links ---



def _share_origin():
    """Origin for share URLs, never from an untrusted Host header.

    A spoofed Host would otherwise put an attacker domain into
    the printed share link and QR code, leaking the bearer token
    to whoever scans it. Loopback stays local for development;
    everything else goes through the allowlisted public base.
    """
    origin = monitor.public_origin()
    if origin:
        return origin
    local = urlsplit(request.host_url).hostname in {
        "localhost", "127.0.0.1", "::1"}
    if local:
        return request.scheme + "://" + request.host
    return checker.public_base()

@bp.route("/runs/<int:run_id>/share", methods=["POST"])
@_login_required
def create_share(run_id):
    _owned_run(run_id)
    try:
        days = int(request.form.get("expires_days", ""))
    except ValueError:
        days = None
    if days not in SHARE_EXPIRY_DAYS:
        g.share_error = "Pick an expiry of 1, 7, 30, or 90 days."
        return current_app.view_functions["run_detail"](run_id=run_id), 400
    origin = _share_origin()
    token = secrets.token_urlsafe(32)
    expires_at = (_now() + datetime.timedelta(days=days)).isoformat()
    store.create_share_link(_db(), run_id, token, expires_at)
    share_url = origin + url_for("recurring.share_page", token=token)
    page = current_app.view_functions["run_detail"](run_id=run_id, new_share_url=share_url)
    return _no_store(Response(page))


@bp.route("/runs/<int:run_id>/share/<int:link_id>/revoke", methods=["POST"])
@_login_required
def revoke_share(run_id, link_id):
    if not store.revoke_share_link(_db(), link_id, run_id, session["user_id"]):
        abort(404)
    # Land keyboard users back on the share section, not at
    # the top of the page, after the Revoke button disappears.
    return redirect(url_for("run_detail", run_id=run_id)
                    + "#share-heading")


def _public(resp, status=200):
    resp = Response(resp, status=status) if isinstance(resp, str) else resp
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(resp)


def _shared_run(token):
    link = store.get_active_share_link(_db(), token)
    if link is None:
        return None, None
    return link, store.get_run(_db(), link["run_id"])


def _unavailable(*, invalid_token=False):
    retry_after = _invalid_attempt("share") if invalid_token else None
    if retry_after:
        response = _public("Too many unavailable share link requests. Try again later.", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    return _public(render_template("share_unavailable.html"), 404)


@bp.route("/share/<token>")
def share_page(token):
    link, run = _shared_run(token)
    if run is None:
        return _unavailable(invalid_token=True)
    store.record_share_open(_db(), link["id"])
    dataset = store.get_dataset(_db(), run["dataset_id"])
    grouped_errors = [
        ((group["column"] or "", group["rule"]), group["count"])
        for group in run["violations_summary"]
        if group.get("severity") != "warning"
    ]
    grouped_warnings = [
        ((group["column"] or "", group["rule"]), group["count"])
        for group in run["violations_summary"]
        if group.get("severity") == "warning"
        and not group.get("acknowledged")
    ]
    grouped_acknowledged = [
        (
            (
                group["column"] or "",
                group["rule"],
                (
                    f"{group['group_by']} {group['group']!r}"
                    if group.get("group") is not None
                    else "whole rule"
                ),
            ),
            group["count"],
        )
        for group in run["violations_summary"]
        if group.get("severity") == "warning"
        and group.get("acknowledged")
    ]
    share_url = _share_origin() + url_for(
        "recurring.share_page", token=token)
    try:
        qr_svg = print_identity.qr_svg(
            share_url, "QR code for this share link")
    except ValueError:
        qr_svg = None
    share_violations = run["violations"][:SHARE_VIOLATION_LIMIT]
    previous = store.previous_run_summary(_db(), run["dataset_id"], run["id"])
    return _public(
        render_template(
            "share.html",
            token=token,
            link=link,
            run=run,
            diff=engine.run_diff(run, previous),
            dataset_name=dataset["name"] if dataset else "Dataset",
            verification_code=print_identity.verification_code(
                run["id"], run["score"], dataset["name"]
                if dataset else "Dataset",
                run.get("contract_version_no"), run["created_at"]),
            share_url=share_url,
            qr_svg=qr_svg,
            grouped_errors=grouped_errors,
            grouped_warnings=grouped_warnings,
            grouped_acknowledged=grouped_acknowledged,
            violations=[
                v for v in share_violations if v.get("severity") != "warning"
            ],
            warning_violations=[
                v for v in share_violations
                if v.get("severity") == "warning"
                and not v.get("acknowledged")
            ],
            acknowledged_violations=[
                v for v in share_violations
                if v.get("severity") == "warning"
                and v.get("acknowledged")
            ],
            limit=SHARE_VIOLATION_LIMIT,
            has_source=store.run_has_source_text(_db(), run["id"]),
            file_level_errors=any(
                v.get("row") is None and v.get("severity") != "warning"
                for v in run["violations"]
            ),
        )
    )


def _csv_download(rows, filename):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    for row in rows:
        writer.writerow([_csv_safe(cell) for cell in row])
    return _public(
        Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    )


def split_rows(text, bad_row_numbers):
    """Split CSV text into (header, clean rows, bad rows).

    Row numbers are 1-based data rows, counted the way engine.parse_csv_text
    counts them (blank lines skipped), so they match violation rows. The
    shared parser caps bound legacy stored source text as well.
    """
    records = engine.csv_records(text)
    header = next(records, [])
    clean, bad = [], []
    for row_no, row in enumerate(records, 1):
        (bad if row_no in bad_row_numbers else clean).append(row)
    return header, clean, bad

@bp.route("/share/<token>/<kind>.csv")
def share_download(token, kind):
    if kind not in ("clean", "bad", "violations"):
        return _unavailable()
    link, run = _shared_run(token)
    if run is None:
        return _unavailable(invalid_token=True)
    if kind == "violations":
        rows = [[
            "row", "column", "rule", "severity", "value", "acknowledged",
        ]]
        rows += [
            [
                v["row"] if v["row"] is not None else "",
                v["column"] or "",
                v["rule"],
                v["severity"],
                v["value"] if v["value"] is not None else "",
                "yes" if v.get("acknowledged") else "",
            ]
            for v in run["violations"]
        ]
        if run["violations_truncated"]:
            rows.append([
                "", "", "truncated", "",
                engine.truncation_notice(run), "",
            ])
        return _csv_download(rows, f"run-{run['id']}-violations.csv")
    text = store.get_run_source_text(_db(), run["id"])
    if text is None:
        return _public(
            Response(
                "The source file for this run is no longer available. "
                "Clean and problem row files cannot be downloaded.",
                status=410,
                mimetype="text/plain",
            )
        )
    bad_numbers = set(run["bad_rows"])
    try:
        header, clean, bad = split_rows(text, bad_numbers)
    except (ValueError, csv.Error) as exc:
        return _public(Response(str(exc), status=413, mimetype="text/plain"))
    return _csv_download(
        [header, *(clean if kind == "clean" else bad)],
        f"run-{run['id']}-{kind}-rows.csv",
    )
