"""Ingest API, plus account page re-exports (tracks GM, KC).

Extracted verbatim from recurring.py. recurring re-exports every
name here and registers the views on its blueprints in the
original position, so endpoint names, URLs, and methods are
unchanged. This module is canonical for patching the ingest
limiters and MAX_INGEST_BYTES; the account page and API key
views live in account_page_routes, re-exported here; the
admission, validation, and response builders live in
ingest_admission, re-exported here (track LF); the request
body reading and idempotency dispatch live in ingest_read,
re-exported here (track SM).
"""

import re

from flask import request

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
from ingest_read import (  # noqa: F401  (re-exported)
    _ingest_in_flight,
    _ingest_lock,
    _read_ingest,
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
