"""Ingest admission: run a validated delivery and build the API
response (track LF).

Extracted verbatim from ingest_account.py. ingest_account
re-exports every name here, and recurring re-exports them from
ingest_account, so callers are unchanged. This module is
canonical for patching _json_error, _admit_ingest,
_validate_ingest, _ingest_response, _ingest_slots, and
API_VIOLATION_LIMIT; it never imports ingest_account or
recurring.
"""

import csv
import threading

from flask import jsonify, url_for

import engine
import monitor
import store
from recurring_helpers import _db

API_VIOLATION_LIMIT = 100

_ingest_slots = threading.BoundedSemaphore(2)


def _json_error(message, status, **headers):
    resp = jsonify({"error": message})
    resp.status_code = status
    resp.headers.update(headers)
    return resp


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
