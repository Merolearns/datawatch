"""Run execution and fetched-file handling (track GE).

Extracted verbatim from monitor.py: the fetch admission slot,
fetched-file classification, execute_run, and its delivery
follow-up helpers. monitor re-exports every name here so existing
callers are unchanged; run_execution is canonical for patching
these functions. Alert dispatch goes through resolver callables
monitor wires to its current globals, so patching
monitor.evaluate_alerts, monitor.dispatch_ack_backfill_alerts,
or monitor.dispatch_transition_completions still reaches the
run path exactly as before the split.
"""

import logging
import profile
import threading
from contextlib import contextmanager

import engine
import redos
import store

logger = logging.getLogger("monitor")

# Fixed name for URL-fetched runs: path segments of a source URL can carry
# secrets, so the URL never becomes a visible filename.
URL_FILENAME = "url-fetch.csv"
URL_XLSX_FILENAME = "url-fetch.xlsx"
URL_JSON_FILENAME = "url-fetch.json"
URL_NDJSON_FILENAME = "url-fetch.ndjson"


_fetch_slots = threading.BoundedSemaphore(2)
_fetch_accounts = set()
_fetch_lock = threading.Lock()

# Wired by monitor at import time; fail closed if unwired.
evaluate_alerts_resolver = None
dispatch_ack_backfill_alerts_resolver = None
dispatch_transition_completions_resolver = None


def _evaluate_alerts():
    if evaluate_alerts_resolver is None:
        raise RuntimeError("run_execution.evaluate_alerts_resolver unwired")
    return evaluate_alerts_resolver()


def _dispatch_ack_backfill_alerts():
    if dispatch_ack_backfill_alerts_resolver is None:
        raise RuntimeError(
            "run_execution.dispatch_ack_backfill_alerts_resolver unwired")
    return dispatch_ack_backfill_alerts_resolver()


def _dispatch_transition_completions():
    if dispatch_transition_completions_resolver is None:
        raise RuntimeError(
            "run_execution.dispatch_transition_completions_resolver "
            "unwired")
    return dispatch_transition_completions_resolver()


@contextmanager
def fetch_slot(account_id=None):
    with _fetch_lock:
        admitted = account_id not in _fetch_accounts and _fetch_slots.acquire(False)
        if admitted and account_id is not None:
            _fetch_accounts.add(account_id)
    try:
        yield admitted
    finally:
        if admitted:
            with _fetch_lock:
                if account_id is not None:
                    _fetch_accounts.remove(account_id)
                _fetch_slots.release()


def fetched_file(body, content_type):
    """Decide what a fetched source file is, by content first and the
    declared content type second; the URL path and extension are never
    trusted. Returns (text, table_bytes, filename, kind, encoding)
    with exactly one of the first two set; kind is csv, xlsx, json,
    or ndjson; encoding labels decoded text, else None.
    Raises ValueError with a user-facing message."""
    if engine.is_xlsx_bytes(body):
        return None, body, URL_XLSX_FILENAME, "xlsx", None
    if content_type == engine.XLSX_CONTENT_TYPE:
        raise ValueError(
            "Source declared XLSX but did not return a valid workbook."
        )
    # A declared CSV type wins over the JSON sniff: a CSV whose first
    # line happens to be a JSON object is still the CSV it declared.
    # Ambiguous types (text/plain, octet-stream) still sniff.
    if content_type in ("text/csv", "application/csv",
                        "application/vnd.ms-excel"):
        # Declared CSV still decodes by content (UTF-16, Windows-1252)
        # and the delimiter is sniffed from the header at run time;
        # the declared type only wins over the JSON sniff.
        text, encoding = engine.decode_text_bytes(body)
        return text, None, URL_FILENAME, "csv", encoding
    kind = engine.sniff_json_kind(body)
    if kind == "json":
        return None, body, URL_JSON_FILENAME, "json", None
    if kind == "ndjson":
        return None, body, URL_NDJSON_FILENAME, "ndjson", None
    if content_type in engine.JSON_CONTENT_TYPES:
        raise ValueError(
            "Source declared JSON but did not return a JSON array of "
            "objects or NDJSON."
        )
    text, encoding = engine.decode_text_bytes(body)
    return text, None, URL_FILENAME, "csv", encoding


@engine.validation_job
def execute_run(db_path, dataset, text, filename, source="manual", *, on_save=None, require_data_rows=False, xlsx_bytes=None, json_bytes=None, source_encoding=None):
    """Run the contract against CSV text, XLSX bytes, or JSON/NDJSON
    bytes and save everything.

    XLSX and JSON are parsed under the same caps as CSV and stored as
    normalized CSV text, so re-checks, quotas, retention, and downloads
    behave exactly like a CSV run; the original file is not kept.

    Returns (run_id, validate result). A ValueError from parsing propagates
    to the caller. A PatternUnsafeError from the pattern guard does not
    propagate: the dataset is flagged pattern_blocked and a failed run
    (score 0) is saved instead, so the run page explains what happened.
    Only a later run that passes (zero errors) against the current
    contract version clears the flag, and only an unsafe run against the
    current version sets it; the scheduler never re-runs a blocked
    dataset (see run_due_checks). Every run is pinned to the
    contract version whose snapshot it validated.
    """
    if not dataset.get("current_contract_version_id") or not dataset.get("user_id"):
        # Reload so the contract and the version used by pinning and both
        # block guards come from the same current row.
        dataset = store.get_dataset(db_path, dataset["id"])
    version_id = dataset["current_contract_version_id"]
    # Aggregate quotas first, so a blocked account wastes no validation
    # work. QuotaExceeded is a ValueError with a user-facing message;
    # the scheduler treats it as a skip that moves the schedule forward.
    store.check_run_quota(db_path, dataset["user_id"])
    engine.validate_contract(dataset["contract"])
    binary = xlsx_bytes is not None or json_bytes is not None
    if xlsx_bytes is not None:
        header, rows = engine.parse_xlsx_bytes(xlsx_bytes)
        text = engine.table_to_csv_text(header, rows)
        source_info = "XLSX workbook (first sheet)"
    elif json_bytes is not None:
        header, rows, kind = engine.parse_json_bytes(json_bytes)
        text = engine.table_to_csv_text(header, rows)
        source_info = "JSON array of objects" if kind == "json" else "NDJSON"
    else:
        # Source quota before parsing, so an over-quota account wastes no
        # parse work. Binary-format quota counts the stored CSV text, so
        # it is checked after conversion below.
        store.check_source_quota(db_path, dataset["id"], dataset["user_id"], text)
        # Delimiter sniffed from the header; semicolon, tab, and pipe
        # deliveries (and decimal commas in semicolon files) are
        # stored normalized as comma CSV, like XLSX and JSON.
        numeric_columns = {
            name
            for col in dataset["contract"].get("columns", [])
            if col.get("type") in ("integer", "number")
            for name in (col.get("name"), *(col.get("aliases") or []))
            if name
        }
        _header, rows, text, source_info = engine.parse_delimited_text(
            text, numeric_columns=numeric_columns
        )
        if source_encoding:
            source_info = f"Encoding {source_encoding}, {source_info}"
    if binary:
        store.check_source_quota(db_path, dataset["id"], dataset["user_id"], text)
    if not rows and (require_data_rows or source in ("api", "url")):
        if xlsx_bytes is not None:
            raise ValueError("The XLSX file has no data rows (first sheet).")
        if json_bytes is not None:
            raise ValueError("The JSON file has no data rows.")
        raise ValueError("The CSV has no data rows.")
    filename = engine.shorten(filename, engine.MAX_FILENAME)
    # Duplicate-delivery detection: hash the normalized content and
    # compare with the previous delivery (manual, API, or URL fetch).
    # Scheduled re-checks are never flagged and never become the
    # comparison point. A duplicate is a warning, not an error: the
    # score and violations are exactly what validation produced.
    content_hash = engine.content_hash(text)
    duplicate_of_run_id = None
    if source in ("manual", "api", "url"):
        previous = store.previous_delivery(db_path, dataset["id"])
        if (
            previous is not None
            and previous.get("content_hash")
            and previous["content_hash"] == content_hash
        ):
            duplicate_of_run_id = previous["id"]
    # Warning acknowledgements in force for this contract version:
    # acknowledged warnings stay listed, marked, but weigh zero and
    # stay out of the warnings count alerts and badges read.
    acknowledgements = store.active_warning_acknowledgements(
        db_path, dataset["id"], version_id, source=source
    )
    claimed_ack_ids = []
    if source in ("manual", "api", "url"):
        # Claim next-delivery acknowledgements atomically before
        # validating, so two concurrent deliveries cannot both
        # spend the same one. Scheduled re-checks apply them
        # without claiming. The snapshot is taken here, at
        # validation time, under the pinned contract version;
        # later creation, revocation, or expiry never rewrites
        # this run.
        claimed_ack_ids = store.claim_next_delivery_acknowledgements(
            db_path,
            [
                ack["id"]
                for ack in acknowledgements
                if ack["scope"] == "next_delivery"
            ],
        )
        acknowledgements = [
            ack
            for ack in acknowledgements
            if ack["scope"] != "next_delivery"
            or ack["id"] in claimed_ack_ids
        ]
    ack_matcher = (
        store.warning_acknowledgement_matcher(
            acknowledgements,
            aggregate_cap=store.ack_aggregate_cap_for(
                dataset.get("ack_aggregate_cap"), acknowledgements
            ),
            aggregate_deviation_cap=(
                store.ack_aggregate_deviation_cap_for(
                    dataset.get("ack_aggregate_deviation_cap"),
                    acknowledgements,
                )
            ),
            slot_queue_times=store.ack_refill_slot_times(
                db_path, dataset["id"]
            ),
        )
        if acknowledgements
        else None
    )
    try:
        result = engine.validate(
            rows,
            dataset["contract"],
            acknowledged=ack_matcher,
            group_aliases=store.active_group_aliases(
                db_path, dataset["id"]
            ),
        )
    except redos.PatternUnsafeError as exc:
        # Block only when this snapshot is still the current contract.
        store.set_pattern_blocked(
            db_path, dataset["id"], True, contract_version_id=version_id
        )
        message = (
            f"Pattern for column {exc.column!r} is unsafe: {exc}. "
            "The dataset is blocked from scheduled runs. Edit the contract "
            "to use a simpler pattern, then run a fresh check that passes."
        )
        result = {
            "score": 0.0,
            "passed": False,
            "total_rows": len(rows),
            "checks_run": 0,
            "violations": [
                {
                    "row": None,
                    "column": exc.column,
                    "rule": "pattern",
                    "severity": "error",
                    "message": message,
                    "value": None,
                }
            ],
            "column_stats": {},
            "summary": {"errors": 1, "warnings": 0},
            "acknowledged_warnings": 0,
            "acknowledgement_excess_warnings": 0,
            "acknowledgement_aggregate_excess_warnings": 0,
            "acknowledgement_deviation_excess_warnings": 0,
            "acknowledgement_aggregate_cap": None,
            "acknowledgement_aggregate_deviation_excess_warnings": 0,
            "acknowledgement_aggregate_deviation_cap": None,
            "acknowledgement_provisional_excess_warnings": 0,
        }
        result.update(engine.violation_metadata(result))
        result["column_sources"] = {}
        result["source_info"] = source_info
        result["duplicate_of_run_id"] = duplicate_of_run_id
        run_id = store.save_run(
            db_path, dataset["id"], filename, result, profile=None,
            source=source, contract_version_id=version_id,
            source_csv_text=text, on_save=on_save,
            content_hash=content_hash,
            duplicate_of_run_id=duplicate_of_run_id,
        )
        store.set_last_csv(db_path, dataset["id"], text, filename)
        if claimed_ack_ids:
            store.consume_next_delivery_acknowledgements(
                db_path, claimed_ack_ids, run_id
            )
        _purge_run_sources(db_path, dataset["user_id"])
        _evaluate_alerts()(db_path, dataset, result, run_id)
        _after_delivery(db_path, dataset, source)
        return run_id, result
    result["duplicate_of_run_id"] = duplicate_of_run_id
    result["source_info"] = source_info
    columns = profile.profile_columns(rows, dataset["contract"])
    run_id = store.save_run(
        db_path, dataset["id"], filename, result, profile=columns,
        source=source, contract_version_id=version_id,
        source_csv_text=text, on_save=on_save,
        content_hash=content_hash,
        duplicate_of_run_id=duplicate_of_run_id,
    )
    store.set_last_csv(db_path, dataset["id"], text, filename)
    if ack_matcher is not None:
        store.record_ack_matched_counts(
            db_path, ack_matcher, run_id,
            delivery=source in ("manual", "api", "url"),
        )
        if source in ("manual", "api", "url"):
            # Legacy acknowledgements record their standard
            # guards from this delivery; it was judged under
            # the old unlimited terms, the guards apply from
            # the next delivery, and the owner is alerted so
            # the tightening is never silent. Scheduled
            # re-checks of the same file do not backfill.
            try:
                backfilled = (
                    store.backfill_legacy_acknowledgements(
                        db_path, ack_matcher, run_id
                    )
                )
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning(
                    "event=ack_backfill_error error_type=%s",
                    type(exc).__name__,
                )
                backfilled = []
            _dispatch_ack_backfill_alerts()(
                db_path, dataset, backfilled, run_id
            )
    if claimed_ack_ids:
        store.consume_next_delivery_acknowledgements(
            db_path, claimed_ack_ids, run_id
        )
    if result["passed"]:
        # Unblock only when this snapshot is still the current contract:
        # a fresh passing run is the unblock path (Nov 15 EDIT decision).
        store.set_pattern_blocked(
            db_path, dataset["id"], False, contract_version_id=version_id
        )
    _purge_run_sources(db_path, dataset["user_id"])
    _evaluate_alerts()(db_path, dataset, result, run_id)
    _after_delivery(db_path, dataset, source)
    return run_id, result


def _after_delivery(db_path, dataset, source):
    """Count a saved delivery against rename transitions.

    Only real deliveries count (manual, API, URL fetch);
    scheduled re-checks of the same file do not spend the
    transition. The delivery that spends the last count still
    judged with both names; the old name drops for the next.
    Never raises into the run path.
    """
    if source not in ("manual", "api", "url"):
        return
    try:
        completed = store.record_group_rename_delivery(
            db_path, dataset["id"]
        )
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=rename_transition_error error_type=%s",
            type(exc).__name__,
        )
        return
    _dispatch_transition_completions()(db_path, completed)


def _purge_run_sources(db_path, user_id):
    try:
        store.purge_run_sources(db_path, user_id)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=source_purge_error error_type=%s", type(exc).__name__)
