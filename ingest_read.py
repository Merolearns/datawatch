"""Ingest request body reading and idempotency dispatch (track SM).

Extracted verbatim from ingest_account.py. ingest_account
re-exports every name here and recurring re-exports them
onward, so the in-flight registry and lock keep one identity
at every hop. The body-size cap and the filename sanitizer
stay resident in ingest_account: the cap is patched on that
module by the test suite, so this leaf reads both through the
ingest_account module object at call time. The import at the
bottom of this module is load-bearing and must not be
reordered. Patch ingest_read for the read body; patch
ingest_account for the cap and the sanitizer.
"""

import hashlib
import threading

from flask import jsonify, request

import engine
import store
from ingest_admission import _admit_ingest, _json_error
from recurring_helpers import _db

_ingest_in_flight = {}
_ingest_lock = threading.Lock()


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
        data = upload.read(_ingest_account.MAX_INGEST_BYTES + 1)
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
    if len(data) > _ingest_account.MAX_INGEST_BYTES:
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
    filename = _ingest_account._safe_filename(raw_name, default=default_name)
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


import ingest_account as _ingest_account  # noqa: E402,F401  (call-time seam; do not move)
