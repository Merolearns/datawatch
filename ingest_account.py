"""Ingest API, plus account page re-exports (tracks GM, KC).

Extracted verbatim from recurring.py. recurring re-exports every
name here and registers the views on its blueprints in the
original position, so endpoint names, URLs, and methods are
unchanged. This module is canonical for patching the ingest
limiters and MAX_INGEST_BYTES; the account page and API key
views live in account_page_routes, re-exported here; the
admission, validation, and response builders live in
ingest_admission, re-exported here (track LF).
"""

import hashlib
import re
import threading

from flask import jsonify, request

import engine
import store
from account_page_routes import (  # noqa: F401  (re-exported)
    MAX_ACTIVE_KEYS,
    _account_page,
    account,
    create_api_key,
    render_account_page,
    revoke_api_key,
)
from ingest_admission import (  # noqa: F401  (re-exported)
    API_VIOLATION_LIMIT,
    _admit_ingest,
    _ingest_response,
    _ingest_slots,
    _json_error,
    _validate_ingest,
)
from recurring_helpers import (
    KeyRateLimiter,
    _db,
    _invalid_attempt,
)

MAX_INGEST_BYTES = 5 * 1024 * 1024


# --- Ingest API ---


ingest_limiter = KeyRateLimiter()
account_ingest_limiter = KeyRateLimiter(limit=120)
_ingest_in_flight = {}
_ingest_lock = threading.Lock()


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
