"""Account page, API keys, and the ingest API (track GM).

Extracted verbatim from recurring.py. recurring re-exports every
name here and registers the views on its blueprints in the
original position, so endpoint names, URLs, and methods are
unchanged. This module is canonical for patching the ingest
limiters and MAX_INGEST_BYTES.
"""

import csv
import hashlib
import re
import secrets
import threading

from flask import (
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import engine
import mailer
import monitor
import store
from recurring_helpers import (
    KeyRateLimiter,
    _db,
    _invalid_attempt,
    _login_required,
    _no_store,
)

MAX_ACTIVE_KEYS = 10
MAX_INGEST_BYTES = 5 * 1024 * 1024
API_VIOLATION_LIMIT = 100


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


@_login_required
def account():
    return _account_page()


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


@_login_required
def revoke_api_key(key_id):
    if not store.revoke_api_key(_db(), key_id, session["user_id"]):
        abort(404)
    return redirect(url_for("recurring.account"))


# --- Ingest API ---


ingest_limiter = KeyRateLimiter()
account_ingest_limiter = KeyRateLimiter(limit=120)
_ingest_slots = threading.BoundedSemaphore(2)
_ingest_in_flight = {}
_ingest_lock = threading.Lock()


def _json_error(message, status, **headers):
    resp = jsonify({"error": message})
    resp.status_code = status
    resp.headers.update(headers)
    return resp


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


def register(bp, api_bp):
    """Register the account and ingest views in the original order."""
    bp.add_url_rule("/account", view_func=account)
    bp.add_url_rule(
        "/account/api-keys", view_func=create_api_key, methods=["POST"])
    bp.add_url_rule(
        "/account/api-keys/<int:key_id>/revoke",
        view_func=revoke_api_key, methods=["POST"])
    api_bp.errorhandler(413)(_api_too_large)
    api_bp.add_url_rule(
        "/datasets/<int:dataset_id>/ingest",
        view_func=ingest, methods=["POST"])
