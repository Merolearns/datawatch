"""Shared run execution and the scheduled-monitoring loop.

The manual route and the scheduler both run checks through execute_run, so a
re-check behaves exactly like a manual run.
"""

import hashlib
import hmac
import json
import datetime
import ipaddress
import logging
import os
import profile
import queue
import re
import threading
import time
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit

import engine
import jobqueue
import mailer
import netguard
import redos
import store
import timeutil
import webhook_guards as _webhook_guards_module

logger = logging.getLogger(__name__)

# Fixed name for URL-fetched runs: path segments of a source URL can carry
# secrets, so the URL never becomes a visible filename.
URL_FILENAME = "url-fetch.csv"
URL_XLSX_FILENAME = "url-fetch.xlsx"
URL_JSON_FILENAME = "url-fetch.json"
URL_NDJSON_FILENAME = "url-fetch.ndjson"


_fetch_slots = threading.BoundedSemaphore(2)
_fetch_accounts = set()
_fetch_lock = threading.Lock()
_webhook_workers = []
_webhook_lock = threading.Lock()

# Track ET monitor split: webhook guards live in a leaf module;
# re-exported here so every existing caller is unchanged.
WEBHOOK_CIRCUIT_DECAY_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_DECAY_SECONDS
WEBHOOK_CIRCUIT_FAILURES = _webhook_guards_module.WEBHOOK_CIRCUIT_FAILURES
WEBHOOK_CIRCUIT_OPEN_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_OPEN_SECONDS
WEBHOOK_CIRCUIT_PROBE_SECONDS = _webhook_guards_module.WEBHOOK_CIRCUIT_PROBE_SECONDS
WEBHOOK_DATASET_HOURLY_CAP = _webhook_guards_module.WEBHOOK_DATASET_HOURLY_CAP
WEBHOOK_DATASET_INFLIGHT_CAP = _webhook_guards_module.WEBHOOK_DATASET_INFLIGHT_CAP
WEBHOOK_DATASET_QUEUE_CAP = _webhook_guards_module.WEBHOOK_DATASET_QUEUE_CAP
WEBHOOK_GLOBAL_HOURLY_CAP = _webhook_guards_module.WEBHOOK_GLOBAL_HOURLY_CAP
WEBHOOK_HOST_HOURLY_CAP = _webhook_guards_module.WEBHOOK_HOST_HOURLY_CAP
WEBHOOK_QUEUE_MAX = _webhook_guards_module.WEBHOOK_QUEUE_MAX
_FairWebhookQueue = _webhook_guards_module._FairWebhookQueue
_circuit_conn = _webhook_guards_module._circuit_conn
_circuit_state_persisted = _webhook_guards_module._circuit_state_persisted
_claim_probe_persisted = _webhook_guards_module._claim_probe_persisted
_ensure_backfill_meta = _webhook_guards_module._ensure_backfill_meta
_hourly_guard_conn = _webhook_guards_module._hourly_guard_conn
_hourly_reserve_persisted = _webhook_guards_module._hourly_reserve_persisted
_hourly_scopes = _webhook_guards_module._hourly_scopes
_note_webhook_outcome = _webhook_guards_module._note_webhook_outcome
_release_probe_persisted = _webhook_guards_module._release_probe_persisted
_renew_probe_claim = _webhook_guards_module._renew_probe_claim
_reset_webhook_guards = _webhook_guards_module._reset_webhook_guards
_webhook_admit = _webhook_guards_module._webhook_admit
_webhook_circuit_dbs = _webhook_guards_module._webhook_circuit_dbs
_webhook_failures = _webhook_guards_module._webhook_failures
_webhook_global_hits = _webhook_guards_module._webhook_global_hits
_webhook_guard_lock = _webhook_guards_module._webhook_guard_lock
_webhook_hits = _webhook_guards_module._webhook_hits
_webhook_host_hits = _webhook_guards_module._webhook_host_hits
_webhook_open_until = _webhook_guards_module._webhook_open_until
_webhook_pending_backfill = _webhook_guards_module._webhook_pending_backfill
_webhook_probe_until = _webhook_guards_module._webhook_probe_until
_webhook_queue = _webhook_guards_module._webhook_queue
last_webhook_backfill = _webhook_guards_module.last_webhook_backfill
reset_webhook_circuit = _webhook_guards_module.reset_webhook_circuit
webhook_backfill_history = _webhook_guards_module.webhook_backfill_history
webhook_circuit_probe_until = _webhook_guards_module.webhook_circuit_probe_until
webhook_circuit_resume = _webhook_guards_module.webhook_circuit_resume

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


def public_origin():
    origin = os.environ.get("DATAWATCH_PUBLIC_ORIGIN")
    if not origin:
        return ""
    try:
        parts = urlsplit(origin)
        host = parts.hostname
        if (
            not origin.startswith("https://") or not host
            or parts.username is not None or parts.password is not None
            or any(ch in origin[8:] for ch in "/?#\\")
            or any(ch.isspace() or ord(ch) <= 32 or ord(ch) >= 127 for ch in origin)
            or parts.port == 0 or origin.endswith(":")
        ):
            raise ValueError
        if parts.netloc.startswith("["):
            ipaddress.IPv6Address(host)
            if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
        elif not all(netguard._LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError
    except ValueError:
        raise ValueError("DATAWATCH_PUBLIC_ORIGIN must be an HTTPS origin without a path, query or fragment.") from None
    return origin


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
        evaluate_alerts(db_path, dataset, result, run_id)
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
            dispatch_ack_backfill_alerts(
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
    evaluate_alerts(db_path, dataset, result, run_id)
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
    dispatch_transition_completions(db_path, completed)


def dispatch_transition_completions(db_path, completed):
    """Alert once per finished rename transition. Messages carry
    no group values, matching the audit log."""
    created = []
    for done in completed or []:
        if done["blocked"]:
            message = (
                "A group rename transition finished, but the old "
                "expected group name could not drop automatically "
                "because the contract would no longer validate. "
                "Edit the expected list on the dataset page."
            )
        elif done["dropped"]:
            message = (
                "A group rename transition finished: the old "
                "expected group name was dropped, so deliveries "
                "must use the new name from now on."
            )
        else:
            continue
        alert_id = store.create_alert(
            db_path,
            done["dataset_id"],
            None,
            "group_rename_transition_completed",
            message,
            dedupe_key=f"group-rename-transition:{done['id']}",
        )
        if alert_id is None:
            continue
        alert = {
            "id": alert_id,
            "dataset_id": done["dataset_id"],
            "run_id": None,
            "rule": "group_rename_transition_completed",
            "message": message,
            "acknowledged": 0,
        }
        created.append(alert)
        dataset = {
            "id": done["dataset_id"],
            "name": done["dataset_name"],
        }
        dispatch_webhook(db_path, dataset, alert)
        dispatch_email_alert(db_path, dataset, alert)
    return created


def evaluate_group_rename_transitions(db_path, now=None):
    """Finish day-based rename transitions whose span ended."""
    completed = store.expire_group_rename_transitions(db_path, now=now)
    return dispatch_transition_completions(db_path, completed)


def _purge_run_sources(db_path, user_id):
    try:
        store.purge_run_sources(db_path, user_id)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=source_purge_error error_type=%s", type(exc).__name__)


def _guard_sentence(result):
    """Guard disclosure for alert text, or empty string.
    Counts only: no acknowledged values or group names ever
    ride an alert, webhook, or email."""
    sentence = engine.guard_disclosure(
        result.get("acknowledgement_excess_detail")
    )
    return f" {sentence}" if sentence else ""


def evaluate_alerts(db_path, dataset, result, run_id):
    """Create alerts for any rule the run broke. Returns the created alerts."""
    rules = store.get_alert_rules(db_path, dataset["id"])
    created = []
    run = store.get_run(db_path, run_id)
    filename = run["filename"] if run else dataset["name"]

    score_below = rules.get("score_below")
    # A warn-only run never pages through the score rule: warnings
    # alert only when the owner set a warnings threshold. Without
    # this, a pre-existing score threshold would page on exactly the
    # noise warning severity exists to silence.
    warn_only = (
        result["summary"]["errors"] == 0
        and result["summary"]["warnings"] > 0
        and rules.get("warnings_above") is None
    )
    if score_below is not None and result["score"] < score_below and not warn_only:
        message = (
            f"Score {result['score']} fell below {score_below} on {filename}"
        )
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "score_below", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "score_below",
                "message": message,
                "acknowledged": 0,
            }
        )

    errors_above = rules.get("errors_above")
    if errors_above is not None and result["summary"]["errors"] > errors_above:
        errors = result["summary"]["errors"]
        message = (
            f"{errors} errors exceeded the limit of {errors_above} on {filename}"
        )
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "errors_above", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "errors_above",
                "message": message,
                "acknowledged": 0,
            }
        )

    # Warnings alert only when the owner set a warnings threshold;
    # by default a warn-only delivery never pages anyone.
    warnings_above = rules.get("warnings_above")
    if warnings_above is not None and result["summary"]["warnings"] > warnings_above:
        warnings = result["summary"]["warnings"]
        message = (
            f"{warnings} warnings exceeded the limit of {warnings_above}"
            f" on {filename}"
        )
        provisional_excess = result.get(
            "acknowledgement_provisional_excess_warnings", 0
        )
        if provisional_excess:
            message += (
                f". {provisional_excess} of them count again "
                "because provisional recorded acknowledgement "
                "limits were exceeded; those limits were "
                "learned from one delivery and are provisional "
                "until confirmed, adjusted, or rolled back "
                "on the dataset page. If that delivery was "
                "unusual, adjust the limits there"
            )
        message += _guard_sentence(result)
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "warnings_above", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "warnings_above",
                "message": message,
                "acknowledged": 0,
            }
        )

    aggregate_deviation_excess = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    if aggregate_deviation_excess:
        cap = result.get(
            "acknowledgement_aggregate_deviation_cap"
        )
        message = (
            "The known differences you acknowledged in "
            f"{filename} add up past the dataset total "
            "absolute deviation limit"
            + (f" of {cap}" if cap else "")
            + f", so the {aggregate_deviation_excess} "
            "largest count as warnings again. Raise or clear "
            "the dataset aggregate deviation cap on the "
            "dataset page; clearing returns to the derived "
            "default, it does not remove the cap."
        ) + _guard_sentence(result)
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id,
            "ack_aggregate_deviation_cap", message,
            dedupe_key=(
                f"ack-agg-dev-cap:{dataset['id']}:{cap}"
            ),
        )
        if alert_id is not None:
            created.append(
                {
                    "id": alert_id,
                    "dataset_id": dataset["id"],
                    "run_id": run_id,
                    "rule": "ack_aggregate_deviation_cap",
                    "message": message,
                    "acknowledged": 0,
                }
            )
    created.extend(_row_count_alert(db_path, dataset, result, run_id))
    for alert in created:
        dispatch_webhook(db_path, dataset, alert, run)
        dispatch_email_alert(db_path, dataset, alert, run)
    return created


def _row_count_alert(db_path, dataset, result, run_id):
    pct = store.get_dataset_settings(db_path, dataset["id"])["row_count_change_pct"]
    previous = store.previous_run(db_path, dataset["id"], run_id)
    if pct is None or previous is None:
        return []
    before, now_rows = previous["total_rows"], result["total_rows"]
    if before > 0:
        change = (now_rows - before) / before * 100
        if abs(change) <= pct:
            return []
        message = (
            f"Row count changed {change:+.1f}% from {before} to {now_rows}"
            f" (limit {pct:g}%)"
        )
    elif now_rows > 0:
        message = f"Row count changed from 0 to {now_rows} (limit {pct:g}%)"
    else:
        return []
    alert_id = store.create_alert(
        db_path, dataset["id"], run_id, "row_count_change", message
    )
    return [
        {
            "id": alert_id,
            "dataset_id": dataset["id"],
            "run_id": run_id,
            "rule": "row_count_change",
            "message": message,
            "acknowledged": 0,
        }
    ]


def _slack_text(value):
    # Preserve raw data in structured fields. Slack gets plain display text
    # with its reserved entities escaped and formatting markers neutralized.
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .translate(str.maketrans("*_`~@", "＊＿｀～＠")))


def webhook_payload(dataset, alert, run=None):
    payload = {
        "text": f"DataWatch alert for {_slack_text(dataset['name'])}: {_slack_text(alert['message'])}",
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "alert.created",
        "dataset": {"id": dataset["id"], "name": dataset["name"]},
        "alert": {
            "id": alert["id"],
            "rule": alert["rule"],
            "message": alert["message"],
        },
        "run": None,
        "created_at": store._utc_now(),
    }
    if run:
        payload["run"] = {
            "id": run["id"],
            "score": run["score"],
            "errors": run["errors"],
            "total_rows": run["total_rows"],
            "report_path": f"/runs/{run['id']}",
        }
        # Guard totals, counts only (no acknowledged values
        # or group names): precedence counts each excess
        # warning once, guard counts every guard that fired
        # and does not add up to the excess total.
        detail = run.get("acknowledgement_excess_detail")
        precedence = run.get(
            "acknowledgement_excess_reasons"
        )
        guards = run.get("acknowledgement_guard_reasons")
        if precedence is None or guards is None:
            precedence, guards = engine.guard_reason_totals(
                detail
            )
        if guards:
            payload["run"][
                "acknowledgement_excess_reasons"
            ] = precedence
            payload["run"][
                "acknowledgement_guard_reasons"
            ] = guards
        origin = public_origin()
        if origin:
            payload["run"]["report_url"] = origin + payload["run"]["report_path"]
    return payload


def webhook_signature_headers(secret, body, timestamp=None,
                              delivery_id=None,
                              is_probe=False):
    """Signature headers for one delivery (track DA).

    The signature is HMAC-SHA256 keyed with the full
    secret string over the ASCII timestamp, delivery
    id, and recovery-test flag, dot-separated, then
    the exact body bytes. Signing the flag means a
    captured alert cannot be replayed as a recovery
    test or the reverse. The delivery id is stable
    across the two attempts so receivers can dedupe.
    Receivers verify with a constant-time compare and
    reject timestamps more than five minutes from
    their clock in either direction.

    During a rotation overlap (track DC) secret is a
    list, current first, and the header carries one
    comma-separated v1 signature per secret over the
    same material, so a receiver holding either
    secret verifies. Order carries no meaning.
    """
    stamp = str(int(time.time()) if timestamp is None
                else int(timestamp))
    delivery_id = delivery_id or uuid.uuid4().hex
    material = (
        stamp + "." + delivery_id + "."
        + ("1" if is_probe else "0") + "."
    ).encode("ascii") + body
    secrets = ([secret] if isinstance(secret, str)
               else list(secret))
    signatures = [
        "v1=" + hmac.new(
            item.encode("utf-8"), material,
            hashlib.sha256).hexdigest()
        for item in secrets]
    return {
        "X-DataWatch-Timestamp": stamp,
        "X-DataWatch-Delivery-Id": delivery_id,
        "X-DataWatch-Signature": ", ".join(signatures),
    }


def _signing_secret_for(db_path, dataset_id):
    """(secrets, blocked): secrets is the list that
    must sign, current first plus the previous one
    during a rotation overlap (track DC), or None
    when signing is off. Blocked is True when a
    secret exists but cannot be used. Signing fails
    closed: a dataset with signing on never sends
    unsigned or with fewer signatures than the
    overlap promised, so a server-secret change
    cannot silently downgrade the receiver trust
    check (track DA review)."""
    try:
        secrets = store.get_webhook_signing_secrets(
            db_path, dataset_id)
        if secrets:
            return secrets, False
        if store.webhook_signing_status(
                db_path, dataset_id) is None:
            return None, False
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=webhook_signing_unavailable "
            "dataset_id=%s error_type=%s",
            dataset_id, type(exc).__name__)
        return None, True
    logger.warning(
        "event=webhook_signing_unusable dataset_id=%s",
        dataset_id)
    return None, True


def _deliver_webhook(url, payload, is_probe=False,
                     signing_secret=None):
    """Two attempts at most. Returns the outcome dict for the delivery
    log: ok, http_status, error_type, attempts. Logs only the error
    type or status, never the URL."""
    deadline = time.monotonic() + 5
    delivery_id = uuid.uuid4().hex
    result = {"ok": False, "http_status": None, "error_type": None, "attempts": 0}
    for attempt in (1, 2):
        if attempt == 2:
            # Bounded backoff between the only two attempts, inside
            # the same five-second delivery deadline.
            time.sleep(0.25)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        result["attempts"] = attempt
        try:
            # Probe header (track CR): the payload body
            # schema is unchanged; receivers can tell a
            # recovery test from a normal alert by this
            # header alone.
            extra = ({"X-DataWatch-Recovery-Test": "1"}
                     if is_probe else {})
            body = json.dumps(payload).encode("utf-8")
            if signing_secret:
                # Fresh timestamp per attempt, so a retry
                # never carries a stale signature.
                extra.update(webhook_signature_headers(
                    signing_secret, body,
                    delivery_id=delivery_id,
                    is_probe=is_probe))
            status = netguard.post_https_json(
                url, payload, timeout=remaining,
                extra_headers=extra or None,
                body_bytes=body)
            result["http_status"] = status
            result["error_type"] = None
            if 200 <= status < 300:
                result["ok"] = True
                return result
            logger.warning("event=webhook_failed attempt=%s status=%s", attempt, status)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            result["http_status"] = None
            result["error_type"] = type(exc).__name__
            logger.warning(
                "event=webhook_failed attempt=%s error_type=%s",
                attempt,
                type(exc).__name__,
            )
    return result


def _record_delivery(db_path, dataset_id, alert_id, is_test,
                     result, is_probe=False):
    """Best-effort delivery log write; never breaks the alert path.

    A half-open probe delivery is a real alert admitted
    to prove the endpoint again; the log labels it a
    recovery test so its outcome is not mistaken for a
    normal alert (track CP).
    """
    try:
        store.record_webhook_delivery(
            db_path,
            dataset_id,
            alert_id,
            is_test,
            "delivered" if result["ok"] else "failed",
            http_status=result["http_status"],
            error_type=result["error_type"],
            attempts=result["attempts"],
            is_probe=is_probe,
        )
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=webhook_log_failed error_type=%s", type(exc).__name__
        )


def _execute_webhook_job(db_path, job):
    """Deliver one durable webhook job. Delivery outcome
    is final for the job (the delivery itself retries
    internally); only an unexpected worker error sends
    the job back for a backed-off retry, and exhausted
    jobs dead-letter (track EC)."""
    payload = job["payload"]
    dataset_id = job["dataset_id"]
    alert_id = payload.get("alert_id")
    try:
        secrets, blocked = _signing_secret_for(
            db_path, dataset_id)
        if blocked:
            result = {
                "ok": False, "http_status": None,
                "error_type": "signing_unavailable",
                "attempts": 0}
        else:
            result = _deliver_webhook(
                payload["url"], payload["payload"],
                signing_secret=secrets)
        _note_webhook_outcome(db_path, dataset_id, result)
        status = result.get("http_status")
        retryable = not result["ok"] and (
            status is None or status == 429
            or (isinstance(status, int) and status >= 500))
        if retryable and result.get("error_type") \
                != "signing_unavailable":
            # Network, timeout, 429, and 5xx failures
            # retry through the queue with backoff;
            # permanent 4xx dead-letters below. The
            # delivery log records only the final
            # outcome, so retries do not double-count.
            outcome = jobqueue.fail(
                db_path, job,
                result.get("error_type")
                or ("http_" + str(status)))
            if outcome == "dead":
                _record_delivery(
                    db_path, dataset_id, alert_id,
                    False, result)
            return
        _record_delivery(
            db_path, dataset_id, alert_id, False, result)
        jobqueue.complete(
            db_path, job["id"],
            claimed_at=job.get("claimed_at"))
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=webhook_worker_failed "
            "dataset_id=%s error_type=%s",
            dataset_id, type(exc).__name__)
        outcome = jobqueue.fail(
            db_path, job, type(exc).__name__)
        if outcome == "dead":
            _record_delivery(
                db_path, dataset_id, alert_id, False,
                {"ok": False, "http_status": None,
                 "error_type": type(exc).__name__,
                 "attempts": 0})


def drain_job_queue(db_path, limit=20):
    """Claim and run due durable jobs (webhook + fetch).
    Called by the scheduler tick, which is also the
    restart-recovery path: jobs queued before a deploy
    drain on the next tick. Returns jobs executed."""
    executed = 0
    for _ in range(limit):
        job = jobqueue.claim(db_path)
        if job is None:
            break
        executed += 1
        if job["kind"] == "webhook":
            _execute_webhook_job(db_path, job)
        elif job["kind"] == "fetch":
            try:
                run_due_checks(
                    db_path,
                    only_dataset_id=job["dataset_id"])
                jobqueue.complete(
                    db_path, job["id"],
                    claimed_at=job.get("claimed_at"))
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning(
                    "event=fetch_job_failed "
                    "dataset_id=%s error_type=%s",
                    job["dataset_id"], type(exc).__name__)
                jobqueue.fail(
                    db_path, job, type(exc).__name__)
        else:
            jobqueue.fail(db_path, job, "unknown_kind")
    return executed


def _webhook_worker():
    while True:
        item = _webhook_queue.get()
        (db_path, dataset_id, alert_id, url, payload,
         probe_claim) = item
        try:
            job = None
            if isinstance(payload, dict) and \
                    payload.get("_job_id") is not None:
                job = jobqueue.claim_id(
                    db_path, payload["_job_id"])
                if job is None:
                    # Scheduler drain already ran it.
                    continue
            if job is not None:
                _execute_webhook_job(db_path, job)
            else:
                # Legacy in-memory item (probe claims are
                # not serializable, so they stay inline
                # in dispatch; this path is defensive).
                secrets, blocked = _signing_secret_for(
                    db_path, dataset_id)
                if blocked:
                    result = {
                        "ok": False, "http_status": None,
                        "error_type": "signing_unavailable",
                        "attempts": 0}
                else:
                    result = _deliver_webhook(
                        url, payload,
                        is_probe=probe_claim is not None,
                        signing_secret=secrets)
                _note_webhook_outcome(
                    db_path, dataset_id, result,
                    probe_claim=probe_claim)
                _record_delivery(
                    db_path, dataset_id, alert_id, False,
                    result,
                    is_probe=probe_claim is not None)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            logger.warning(
                "event=webhook_worker_failed "
                "dataset_id=%s error_type=%s",
                dataset_id, type(exc).__name__)
            try:
                _record_delivery(
                    db_path, dataset_id, alert_id, False,
                    {"ok": False, "http_status": None,
                     "error_type": type(exc).__name__,
                     "attempts": 0},
                    is_probe=item[5] is not None)
            except Exception:  # noqa: BLE001 - deliberate: one failure must not stop the others
                pass
        finally:
            _webhook_queue.task_done(item)


def dispatch_webhook(db_path, dataset, alert, run=None):
    """Send a new alert to the dataset's webhook, if one is set. Never raises.

    Workers deliver alerts from a bounded queue.
    DATAWATCH_WEBHOOK_SYNC=1 delivers inline instead (tests use it).
    """
    try:
        url = store.get_dataset_settings(db_path, dataset["id"])["webhook_url"]
        if not url:
            return None
        blocked, probe_claim = _webhook_admit(
            db_path, dataset["id"], url)
        if blocked:
            logger.warning(
                "event=webhook_%s dataset_id=%s", blocked, dataset["id"])
            result = {"ok": False, "http_status": None,
                      "error_type": blocked, "attempts": 0}
            _record_delivery(
                db_path, dataset["id"], alert["id"], False, result)
            return result
        payload = webhook_payload(dataset, alert, run)
        if os.environ.get("DATAWATCH_WEBHOOK_SYNC") == "1" \
                or probe_claim is not None:
            secrets, blocked = _signing_secret_for(
                db_path, dataset["id"])
            if blocked:
                result = {"ok": False, "http_status": None,
                          "error_type": "signing_unavailable",
                          "attempts": 0}
            else:
                result = _deliver_webhook(
                    url, payload,
                    is_probe=probe_claim is not None,
                    signing_secret=secrets)
            _note_webhook_outcome(
                db_path, dataset["id"], result,
                probe_claim=probe_claim)
            _record_delivery(
                db_path, dataset["id"], alert["id"], False,
                result, is_probe=probe_claim is not None)
            return result
        job_id = jobqueue.enqueue(
            db_path, "webhook", dataset["id"],
            {"url": url, "payload": payload,
             "alert_id": alert["id"]},
            max_pending_total=(
                _webhook_guards_module.WEBHOOK_QUEUE_MAX),
            max_pending_per_dataset=(
                _webhook_guards_module
                .WEBHOOK_DATASET_QUEUE_CAP))
        if job_id is None:
            raise queue.Full
        with _webhook_lock:
            while len(_webhook_workers) < 2:
                worker = threading.Thread(target=_webhook_worker, daemon=True)
                worker.start()
                _webhook_workers.append(worker)
        try:
            _webhook_queue.put_nowait(
                (db_path, dataset["id"], alert["id"], url,
                 {"_job_id": job_id}, None)
            )
        except queue.Full:
            # Durable job stays pending; the scheduler
            # tick drains it. Not a drop.
            logger.warning(
                "event=webhook_wakeup_full "
                "dataset_id=%s", dataset["id"])
    except queue.Full:
        if probe_claim and probe_claim[0] == "db":
            _release_probe_persisted(
                db_path, dataset["id"], probe_claim[1])
        with _webhook_guard_lock:
            _webhook_probe_until.pop(
                (str(db_path), dataset["id"]), None)
        logger.warning("event=webhook_queue_full")
        _record_delivery(
            db_path,
            dataset["id"],
            alert["id"],
            False,
            {"ok": False, "http_status": None,
             "error_type": "queue_full", "attempts": 0},
        )
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=webhook_dispatch_error error_type=%s", type(exc).__name__)
        return None



def webhook_test_payload(dataset):
    """Clearly labeled test payload, same shape family as alert posts."""
    return {
        "text": (
            f"DataWatch test alert for {_slack_text(dataset['name'])}: "
            "webhook delivery is working. This is a test, not a real alert."
        ),
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "webhook.test",
        "dataset": {"id": dataset["id"], "name": dataset["name"]},
        "alert": None,
        "run": None,
        "created_at": store._utc_now(),
    }


def send_test_webhook(db_path, dataset):
    """Synchronous test delivery so the owner sees the outcome at once.
    Returns the outcome dict, or None when no webhook URL is set.
    The attempt is recorded in the delivery log either way."""
    url = store.get_dataset_settings(db_path, dataset["id"])["webhook_url"]
    if not url:
        return None
    # A test send bypasses the circuit breaker so the owner can prove
    # a fixed endpoint works again; it still counts against the
    # hourly caps, updates the breaker, and the route caps test
    # sends per dataset per hour.
    blocked, _claim = _webhook_admit(
        db_path, dataset["id"], url, bypass_circuit=True)
    if blocked:
        result = {"ok": False, "http_status": None,
                  "error_type": blocked, "attempts": 0}
        _record_delivery(db_path, dataset["id"], None, True, result)
        return result
    secrets, blocked = _signing_secret_for(
        db_path, dataset["id"])
    if blocked:
        result = {"ok": False, "http_status": None,
                  "error_type": "signing_unavailable",
                  "attempts": 0}
    else:
        result = _deliver_webhook(
            url, webhook_test_payload(dataset),
            signing_secret=secrets)
    _note_webhook_outcome(
        db_path, dataset["id"], result, bypass=True)
    _record_delivery(db_path, dataset["id"], None, True, result)
    return result


def dispatch_email_alert(db_path, dataset, alert, run=None):
    """Email a new alert to the verified owner address when the dataset
    opted in. Never raises; no-ops until a real mail transport is
    configured (see mailer.py). Dedupe matches in-app alerts: only
    newly created alerts reach here, freshness alerts are deduped by
    their dedupe_key before dispatch, and claim_alert_email allows
    exactly one send attempt per alert."""
    try:
        if not mailer.is_enabled():
            return None
        target = store.get_alert_email_target(db_path, dataset["id"])
        if not target:
            return None
        if not store.claim_alert_email(db_path, alert.get("id")):
            return None
        lines = [
            f"DataWatch alert for {dataset['name']}:",
            "",
            alert["message"],
        ]
        if run:
            lines += [
                "",
                f"Score: {run['score']}",
                f"Errors: {run['errors']}",
                f"Rows: {run['total_rows']}",
            ]
            sentence = engine.guard_disclosure(
                run.get("acknowledgement_excess_detail")
            )
            if sentence:
                lines += ["", sentence]
            origin = mailer.configured_origin()
            if origin:
                lines += ["", f"Report: {origin}/runs/{run['id']}"]
        lines += [
            "",
            "You get these because email alerts are on for this dataset.",
            "Turn them off on the dataset page in DataWatch.",
        ]
        queued = mailer.dispatch(
            target,
            f"DataWatch alert: {dataset['name']}",
            "\n".join(lines),
            kind="alert",
        )
        if not queued:
            store.release_alert_email(db_path, alert.get("id"))
        return queued
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=email_alert_dispatch_error error_type=%s", type(exc).__name__
        )
        return None


def evaluate_freshness(db_path, now=None):
    """Alert once per local day for datasets with no delivery by their deadline."""
    now = now or timeutil.utc_now()
    created = []
    for setting in store.list_freshness_settings(db_path):
        dataset_id = setting["dataset_id"]
        try:
            offset_min = setting["freshness_utc_offset_minutes"] or 0
            offset = datetime.timedelta(minutes=offset_min)
            local_now = now + offset
            hour, minute = (int(part) for part in setting["freshness_time"].split(":"))
            deadline_local = local_now.replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if local_now < deadline_local:
                continue
            deadline_utc = deadline_local - offset
            if datetime.datetime.fromisoformat(setting["created_at"]) > deadline_utc:
                continue
            previous_deadline = deadline_utc - datetime.timedelta(days=1)
            if store.latest_delivery_run(
                db_path, dataset_id, previous_deadline.isoformat(), deadline_utc.isoformat()
            ):
                continue
            local_date = deadline_local.date().isoformat()
            sign = "+" if offset_min >= 0 else "-"
            utc_label = f"UTC{sign}{abs(offset_min) // 60:02d}:{abs(offset_min) % 60:02d}"
            message = (
                f"No new data arrived by {setting['freshness_time']} {utc_label}"
                f" on {local_date}."
            )
            alert_id = store.create_alert(
                db_path,
                dataset_id,
                None,
                "freshness_missed",
                message,
                dedupe_key=f"freshness:{dataset_id}:{local_date}",
            )
            if alert_id is None:
                continue
            alert = {
                "id": alert_id,
                "dataset_id": dataset_id,
                "run_id": None,
                "rule": "freshness_missed",
                "message": message,
                "acknowledged": 0,
            }
            created.append(alert)
            dispatch_webhook(
                db_path, {"id": dataset_id, "name": setting["name"]}, alert
            )
            dispatch_email_alert(
                db_path, {"id": dataset_id, "name": setting["name"]}, alert
            )
        except Exception as exc:  # one dataset must not stop the others
            logger.warning(
                "event=freshness_error dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )
    return created


def dispatch_ack_backfill_alerts(
    db_path, dataset, backfilled, run_id
):
    """Alert once per legacy acknowledgement whose guards were
    just recorded from a delivery. Messages carry column, rule,
    and the recorded limits, never the acknowledged value."""
    created = []
    for ack in backfilled or []:
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            f"A legacy warning acknowledgement ({group}) now "
            "has the standard guards recorded from the latest "
            f"delivery: it covers up to {ack['ceiling']} "
            "warnings per delivery"
        )
        if ack.get("deviation_bound") is not None:
            message += (
                ", with a deviation bound of "
                f"{ack['deviation_bound']}"
            )
        message += (
            ", from the next delivery. This delivery was not "
            "checked against any limit: it was judged under "
            "the old unlimited terms, and the limits were "
            "learned from this one file. If this file was not "
            "normal, adjust or roll back the recorded limits. "
            "They are provisional"
        )
        if ack.get("provisional_until"):
            message += f" until {ack['provisional_until'][:10]}"
        message += (
            ": confirm them, adjust them, or roll back to "
            "unlimited on the dataset page. Silence "
            "auto-confirms them with an alert."
        )
        alert_id = store.create_alert(
            db_path,
            ack["dataset_id"],
            run_id,
            "ack_backfilled",
            message,
            dedupe_key=f"ack-backfilled:{ack['id']}",
        )
        if alert_id is None:
            continue
        alert = {
            "id": alert_id,
            "dataset_id": ack["dataset_id"],
            "run_id": run_id,
            "rule": "ack_backfilled",
            "message": message,
            "acknowledged": 0,
        }
        created.append(alert)
        target = {
            "id": ack["dataset_id"],
            "name": ack.get("dataset_name") or dataset["name"],
        }
        dispatch_webhook(db_path, target, alert)
        dispatch_email_alert(db_path, target, alert)
    return created


def _dispatch_ack_lifecycle_alert(
    db_path, ack, rule, message, dedupe_key
):
    alert_id = store.create_alert(
        db_path, ack["dataset_id"], None, rule, message,
        dedupe_key=dedupe_key,
    )
    if alert_id is None:
        return None
    alert = {
        "id": alert_id,
        "dataset_id": ack["dataset_id"],
        "run_id": None,
        "rule": rule,
        "message": message,
        "acknowledged": 0,
    }
    dataset = {
        "id": ack["dataset_id"],
        "name": ack["dataset_name"],
    }
    dispatch_webhook(db_path, dataset, alert)
    dispatch_email_alert(db_path, dataset, alert)
    return alert


def evaluate_acknowledgement_alerts(db_path, now=None):
    """Alert once per acknowledgement lifecycle event: expiring
    within the warning window, expired, or reactivated by a
    contract change. Dedupe is persisted on the acknowledgement
    row, so repeat ticks never re-alert. Expiry and reactivation
    alert only when observed within the recent window, so
    acknowledgements that ended before this shipped do not flood
    on the first tick; the marker and audit entry still record
    that the end was observed. Messages carry column and rule
    only, never the acknowledged value or note.

    The same tick auto-confirms provisional backfilled guards
    whose review window passed, and runs the forced-review
    deadline for legacy acknowledgements on scheduled-only
    datasets: deadline set one cadence-scaled window out
    (30 days floor) with an alert, warned 7 days before,
    paused at the deadline with an alert until explicit
    limits or a real delivery backfills it, and cleared with
    an alert when the dataset stops being scheduled-only.
    Archived datasets are excluded throughout."""
    now = now or timeutil.utc_now()
    now_iso = now.isoformat()
    created = []
    try:
        store.expire_orphan_refill_slots(db_path, now=now)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=refill_slot_expiry_error error_type=%s",
            type(exc).__name__,
        )
    try:
        auto_confirmed = (
            store.confirm_expired_provisional_backfills(
                db_path, now=now
            )
        )
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=ack_auto_confirm_error error_type=%s",
            type(exc).__name__,
        )
        auto_confirmed = []
    for ack in auto_confirmed:
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            f"The provisional recorded limits on a warning "
            f"acknowledgement ({group}) were auto-confirmed "
            "after the review window: it covers up to "
            f"{ack['ceiling']} warnings per delivery"
        )
        if ack.get("deviation_bound") is not None:
            message += (
                ", with a deviation bound of "
                f"{ack['deviation_bound']}"
            )
        message += (
            ". Raise the limits or revoke it on the dataset "
            "page."
        )
        alert = _dispatch_ack_lifecycle_alert(
            db_path, ack, "ack_backfill_auto_confirmed",
            message, f"ack-auto-confirmed:{ack['id']}",
        )
        if alert is not None:
            created.append(alert)
    for ack in store.provisional_backfills_expiring(
        db_path, now=now
    ):
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            "Reminder: the provisional recorded limits on a "
            f"warning acknowledgement ({group}) auto-confirm "
            f"on {ack['backfill_provisional_until'][:10]} if "
            "you do nothing. They were learned from one "
            "delivery; confirm, adjust, or roll them back on "
            "the dataset page before then if that delivery "
            "was not normal."
        )
        alert = _dispatch_ack_lifecycle_alert(
            db_path, ack, "ack_backfill_provisional_reminder",
            message,
            "ack-provisional-reminder:"
            f"{ack['id']}:{ack['backfill_provisional_until']}",
        )
        if alert is not None:
            created.append(alert)
    review_warn_until = (
        now
        + datetime.timedelta(days=store.ACK_REVIEW_WARNING_DAYS)
    ).isoformat()
    for ack in store.acknowledgement_alert_candidates(db_path):
        try:
            if ack["contract_version_id"] != (
                ack["current_contract_version_id"]
            ):
                continue
            if ack["expires_at"] and ack["expires_at"] <= now_iso:
                continue
            if not store.ack_is_legacy(ack):
                continue
            # A rolled-back (declined) acknowledgement is
            # still legacy: forced review reapplies on
            # scheduled-only datasets, so rollback cannot
            # convert review into permanent unlimited cover.
            scheduled_only = bool(
                ack.get("schedule_enabled")
                and not ack.get("source_url")
            )
            group = (
                f"{ack['column_name'] or 'whole file'} "
                f"{ack['rule']}"
            )
            deadline = ack.get("review_deadline_at")
            if deadline is not None and not scheduled_only:
                # The dataset gained a real delivery path
                # (schedule disabled or a source URL set), so
                # the forced-review deadline no longer applies:
                # clear it and say so, instead of pausing an
                # acknowledgement that can now backfill.
                if not store.clear_ack_review_deadline(
                    db_path, ack, now=now
                ):
                    continue
                message = (
                    f"The review deadline on a legacy warning "
                    f"acknowledgement ({group}) was cleared "
                    "because this dataset is no longer "
                    "scheduled-only: a real delivery can now "
                    "record its limits. It stays unlimited "
                    "until that delivery, or set explicit "
                    "limits on the dataset page."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack,
                    "ack_review_deadline_cleared", message,
                    f"ack-review-cleared:{ack['id']}:"
                    f"{deadline[:10]}",
                )
                if alert is not None:
                    created.append(alert)
                continue
            if deadline is None:
                if not scheduled_only:
                    continue
                # Cadence-scaled: a monthly dataset gets
                # windows that span real deliveries, not a
                # fixed 30 days.
                windows = store.ack_cadence_windows(
                    db_path, ack["dataset_id"]
                )
                review_days = windows["review_days"]
                deadline = (
                    now
                    + datetime.timedelta(days=review_days)
                ).isoformat()
                if not store.set_ack_review_deadline(
                    db_path, ack["id"], deadline,
                    basis=store.cadence_basis_snapshot(
                        windows, "review", now=now
                    ),
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) has no recorded limits and "
                    "this dataset only runs scheduled "
                    "re-checks, so no delivery will record "
                    "them. Review it by "
                    f"{deadline[:10]}: set explicit limits "
                    "on the dataset page, or deliver a real "
                    "file to record them. After that date it "
                    "pauses and those warnings count again "
                    "on scheduled re-checks."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_deadline_set",
                    message,
                    f"ack-review-deadline:{ack['id']}:"
                    f"{deadline[:10]}",
                )
                if alert is not None:
                    created.append(alert)
                continue
            if deadline <= now_iso:
                if ack.get("review_paused_alerted_at"):
                    continue
                if not store.mark_ack_review_alerted(
                    db_path, ack, "review_paused", now=now
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) reached its review deadline "
                    f"on {deadline[:10]} and is paused: "
                    "those warnings count again on "
                    "scheduled re-checks. Set explicit "
                    "limits on the dataset page, or deliver "
                    "a real file to record them and resume "
                    "it."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_paused",
                    message,
                    f"ack-review-paused:{ack['id']}:"
                    f"{deadline[:10]}",
                )
                if alert is not None:
                    created.append(alert)
            elif deadline <= review_warn_until:
                if ack.get("review_warned_at"):
                    continue
                if not store.mark_ack_review_alerted(
                    db_path, ack, "review_warned", now=now
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) reaches its review deadline "
                    f"on {deadline[:10]}. Set explicit "
                    "limits on the dataset page, or deliver "
                    "a real file to record them, before it "
                    "pauses and those warnings count again "
                    "on scheduled re-checks."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_warning",
                    message,
                    f"ack-review-warning:{ack['id']}:"
                    f"{deadline[:10]}",
                )
                if alert is not None:
                    created.append(alert)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            logger.warning(
                "event=ack_review_error ack_id=%s "
                "error_type=%s",
                ack["id"],
                type(exc).__name__,
            )
    warn_until = (
        now + datetime.timedelta(days=store.ACK_EXPIRY_WARNING_DAYS)
    ).isoformat()
    recent_from = (
        now - datetime.timedelta(days=store.ACK_ALERT_RECENT_DAYS)
    ).isoformat()
    for ack in store.acknowledgement_alert_candidates(db_path):
        try:
            kind = None
            message = None
            group = (
                f"{ack['column_name'] or 'whole file'} {ack['rule']}"
            )
            if ack["contract_version_id"] != (
                ack["current_contract_version_id"]
            ):
                if ack["reactivated_alerted_at"]:
                    continue
                kind = "reactivated"
                version_at = ack["current_version_created_at"] or ""
                if version_at > recent_from:
                    message = (
                        f"A warning acknowledgement ({group}) was "
                        "reactivated by a contract change. Those "
                        "warnings count again from the next run. "
                        "Review it on the dataset page."
                    )
            elif ack["expires_at"] and ack["expires_at"] <= now_iso:
                if ack["expired_alerted_at"]:
                    continue
                kind = "expired"
                if ack["expires_at"] > recent_from:
                    message = (
                        f"A warning acknowledgement ({group}) has "
                        "expired. Those warnings count again from "
                        "the next run. Review or renew it on the "
                        "dataset page."
                    )
            elif ack["expires_at"] and ack["expires_at"] <= warn_until:
                if ack["expiry_alerted_at"]:
                    continue
                kind = "expiring"
                message = (
                    f"A warning acknowledgement ({group}) expires "
                    f"on {ack['expires_at'][:10]}. After that, "
                    "those warnings count again. Renew it on the "
                    "dataset page to keep them acknowledged."
                )
            if kind is None:
                continue
            if not store.mark_acknowledgement_alerted(
                db_path, ack, kind, now=now
            ):
                continue
            if message is None:
                continue
            # Dedupe per event instance: a renewed acknowledgement
            # expires on a new date and must warn again, and a
            # reactivation is tied to the version that caused it.
            discriminator = (
                ack["current_contract_version_id"]
                if kind == "reactivated"
                else (ack["expires_at"] or "")[:10]
            )
            alert_id = store.create_alert(
                db_path,
                ack["dataset_id"],
                None,
                f"ack_{kind}",
                message,
                dedupe_key=f"ack-{kind}:{ack['id']}:{discriminator}",
            )
            if alert_id is None:
                continue
            alert = {
                "id": alert_id,
                "dataset_id": ack["dataset_id"],
                "run_id": None,
                "rule": f"ack_{kind}",
                "message": message,
                "acknowledged": 0,
            }
            created.append(alert)
            dataset = {
                "id": ack["dataset_id"],
                "name": ack["dataset_name"],
            }
            dispatch_webhook(db_path, dataset, alert)
            dispatch_email_alert(db_path, dataset, alert)
        except Exception as exc:  # one ack must not stop the others
            logger.warning(
                "event=ack_alert_error ack_id=%s error_type=%s",
                ack["id"],
                type(exc).__name__,
            )
    return created


def _add_minutes(iso, minutes):
    when = datetime.datetime.fromisoformat(iso)
    return (when + datetime.timedelta(minutes=minutes)).isoformat()


def run_due_checks(db_path, now=None, only_dataset_id=None):
    """Run every due schedule once. Returns the runs actually made.

    only_dataset_id scopes the run to one dataset: the
    durable fetch job path (track EC)."""
    if now is None:
        now = store._utc_now()
    made = []

    for schedule in store.list_due_schedules(db_path, now):
        if only_dataset_id is not None and \
                schedule["dataset_id"] != only_dataset_id:
            continue
        dataset_id = schedule["dataset_id"]
        interval = schedule["interval_minutes"]
        next_run_at = _add_minutes(now, interval)
        try:
            if store.is_pattern_blocked(db_path, dataset_id):
                # Quarantined after a pattern timeout: the scheduler must
                # never re-run it. Keep the schedule moving so it does not
                # spin every tick; a manual run is the only unblock path.
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
                continue
            settings = store.get_dataset_settings(db_path, dataset_id)
            source_url = settings["source_url"]
            xlsx_bytes = json_bytes = None
            source_encoding = None
            if source_url:
                # A failed fetch raises into the except below: no run is
                # made and the schedule still moves forward.
                with fetch_slot() as admitted:
                    if not admitted:
                        continue
                    # Host-bound: never send a header saved for a
                    # different source host.
                    header = store.bound_source_header(settings)
                    body, content_type = netguard.fetch_https_file(
                        source_url, extra_header=header
                    )
                text, table_bytes, filename, kind, source_encoding = (
                    fetched_file(body, content_type)
                )
                if kind == "xlsx":
                    xlsx_bytes = table_bytes
                elif kind in ("json", "ndjson"):
                    json_bytes = table_bytes
                stored = {"text": text, "filename": filename}
                source = "url"
            else:
                stored = store.get_last_csv(db_path, dataset_id)
                source = "scheduled"
            if stored is None:
                # Nothing to re-check yet; move the next run forward so the
                # schedule does not spin every tick.
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
                continue
            dataset = store.get_dataset(db_path, dataset_id)
            run_id, _result = execute_run(
                db_path, dataset, stored["text"], stored["filename"],
                source=source, xlsx_bytes=xlsx_bytes, json_bytes=json_bytes,
                source_encoding=source_encoding,
            )
            store.touch_schedule(
                db_path, schedule["id"], now, next_run_at
            )
            made.append({"dataset_id": dataset_id, "run_id": run_id})
            logger.info("event=scheduled_run dataset_id=%s run_id=%s", dataset_id, run_id)
        except engine.ValidationBusy:
            # Leave the schedule due so the next tick can retry. The
            # validation gate is nonblocking with two slots shared by
            # manual, API, checker, and scheduled work, so a busy gate
            # delays a due check to a later tick instead of queueing it
            # behind long validations; the schedule stays due and is
            # retried every tick until a slot frees. A check can be
            # delayed while both slots stay busy, but it is never
            # dropped and never blocks a request thread waiting.
            continue
        except store.QuotaExceeded:
            # The account is at a beta quota. Move the schedule forward
            # so it does not spin every tick; checks resume once the
            # account is back under quota and the next interval arrives.
            logger.warning(
                "event=scheduler_quota_skip dataset_id=%s", dataset_id
            )
            try:
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
            except Exception as touch_exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning(
                    "event=scheduler_touch_error dataset_id=%s error_type=%s",
                    dataset_id,
                    type(touch_exc).__name__,
                )
        except Exception as exc:  # one dataset must not stop the others
            logger.warning(
                "event=scheduler_skip dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )
            try:
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
            except Exception as touch_exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                # The schedule stays overdue and retries next tick; log it
                # instead of swallowing so the churn is visible.
                logger.warning(
                    "event=scheduler_touch_error dataset_id=%s error_type=%s",
                    dataset_id,
                    type(touch_exc).__name__,
                )

    _retention_cleanup(db_path, now)
    return made


def _retention_cleanup(db_path, now):
    """Apply each dataset's retention rule, blocked or not, with or without
    a schedule. One failing dataset must not stop the others."""
    try:
        dataset_ids = store.list_retention_dataset_ids(db_path)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=retention_list_error error_type=%s", type(exc).__name__)
        return
    for dataset_id in dataset_ids:
        try:
            store.prune_runs(db_path, dataset_id, now=now)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            logger.warning(
                "event=retention_skip dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )


def purge_support_drafts(db_path):
    """Delete expired support drafts, logging count only.

    Track BQ: discarded versions past their undo window and
    live versions past their expiry used to linger until the
    next admin page load. The scheduler now purges daily.
    """
    import pilot

    count = pilot.purge_expired_drafts(db_path)
    if count:
        logger.info(
            "event=support_draft_purge count=%s", count)
    return count


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Daily overlap purge (track DF): previous
    signing secrets past their overlap window are
    removed on schedule instead of lingering
    encrypted on dormant datasets until the next
    signing access, logging the count only. Each
    purge is audited once in the store."""
    count = store.purge_expired_signing_overlaps(
        db_path, now=now, retry=retry)
    if count:
        logger.info(
            "event=signing_overlap_purge count=%s",
            count)
    return count


def retry_interrupted_signing_purge(db_path,
                                    now=None):
    """Hourly resume of an interrupted overlap
    purge (track DL). A purge that crashed after
    some batches committed leaves a partial
    record; instead of waiting for the next daily
    run, the scheduler retries it within the
    hour, at most SIGNING_PURGE_MAX_RETRIES times,
    so a purge that crashes every time cannot
    spin forever. Returns the count purged by the
    retry, or 0 when there is nothing to resume
    or the retry bound is used up."""
    status = store.signing_overlap_purge_status(
        db_path, now=now)
    if not status or not status["interrupted"]:
        return 0
    if status["retries_exhausted"]:
        logger.warning(
            "event=signing_overlap_purge_retry_"
            "exhausted retries=%s",
            status["run_retries"])
        return 0
    logger.warning(
        "event=signing_overlap_purge_retry"
        " attempt=%s batches=%s purged=%s",
        status["run_retries"] + 1,
        status["run_batches"], status["run_purged"])
    return purge_expired_signing_overlaps(
        db_path, now=now, retry=True)


def purge_ops_reauth_failures(db_path, now=None):
    """Hourly limiter housekeeping (tracks CA, CC):
    expired re-auth failure rows are deleted and stale
    reservations settled on schedule instead of
    lingering until the next password check, logging
    the count only."""
    count = store.purge_ops_reauth_failures(
        db_path, now=now)
    if count:
        logger.info(
            "event=ops_reauth_purge count=%s", count)
    return count


def purge_previous_secret_sightings(
        db_path, now=None, environ=None):
    """Daily sighting retention (track BR): rows for
    secrets no longer configured are purged after ninety
    days, logging the count only. Configured current and
    previous secrets keep their rows."""
    env = os.environ if environ is None else environ
    configured = [
        env.get("DATAWATCH_SECRET", ""),
        env.get("DATAWATCH_SECRET_PREVIOUS", "")]
    if configured[1]:
        # Stamp last_seen while configured, so retention
        # runs from the last configured day even if no
        # form token was verified that day.
        store.record_previous_secret_sighting(
            db_path, configured[1],
            env.get("DATAWATCH_SECRET_PREVIOUS_KEY_ID", "")
            or store.DEFAULT_PREVIOUS_KEY_ID, now=now)
    count = store.purge_stale_previous_secret_sightings(
        db_path, configured, now=now)
    if count:
        logger.info(
            "event=previous_secret_sighting_purge "
            "count=%s", count)
    return count


def evaluate_previous_secret_alert(
        db_path, now=None, environ=None):
    """One combined overdue alert per day to the ops
    webhook (tracks BR, BT). Fires when a previous
    secret passes the seven-day rotation window,
    including when the fourteen-day cutoff has stopped
    it verifying. Alternating previous secrets share
    one daily alert naming every overdue key id, and a
    snoozed secret is left out until its snooze ends.
    Plain wording, key ids and ages only, never secret
    values. No DATAWATCH_OPS_WEBHOOK_URL means no alert
    and no claim, so configuring one later still alerts
    that day. Returns the delivery result or None."""
    env = os.environ if environ is None else environ
    previous = env.get("DATAWATCH_SECRET_PREVIOUS", "")
    url = env.get("DATAWATCH_OPS_WEBHOOK_URL", "")
    if not previous or not url:
        return None
    moment = now or timeutil.utc_now()
    since = store.corrected_previous_secret_since(
        db_path, previous) or env.get(
        "DATAWATCH_SECRET_PREVIOUS_SINCE", "")
    override = env.get(
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE", "") == "1"
    override_until = env.get(
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL", "")
    key_id = env.get(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "") or \
        store.DEFAULT_PREVIOUS_KEY_ID
    first_seen = store.record_previous_secret_sighting(
        db_path, previous, key_id, now=moment)
    ages = [
        age for age in (
            store.previous_secret_age_days(
                since, now=moment),
            store.previous_secret_age_days(
                first_seen, now=moment))
        if age is not None]
    if not ages:
        return None
    age = max(ages)
    if age <= store.PREVIOUS_SECRET_WARN_DAYS:
        return None
    current_hash = store._previous_secret_hash(previous)
    candidates = []
    snoozed = []
    current_snooze = store._snoozed_until_for_hash(
        db_path, current_hash, now=moment)
    entry = {
        "secret_hash": current_hash,
        "key_id": key_id, "age_days": age,
        "current": True}
    # A snooze covering the final two days was only
    # allowed because the override was in effect
    # (track BV). If the override has since expired,
    # the snooze no longer silences those last alerts
    # (track BX).
    override_live = store.previous_override_effective(
        override, override_until, now=moment)
    if current_snooze and not (
            age >= store.PREVIOUS_SECRET_REFUSE_DAYS - 1
            and not override_live):
        entry["snoozed_until"] = current_snooze
        snoozed.append(entry)
    else:
        if current_snooze:
            entry["snooze_overridden"] = current_snooze
            store.void_previous_secret_alert_snooze(
                db_path, current_hash)
        candidates.append(entry)
    for other in store.recent_overdue_previous_secrets(
            db_path, now=moment):
        if other["secret_hash"] == current_hash:
            continue
        other = dict(other)
        other["current"] = False
        until = store._snoozed_until_for_hash(
            db_path, other["secret_hash"], now=moment)
        if until:
            other["snoozed_until"] = until
            snoozed.append(other)
        else:
            candidates.append(other)
    if not candidates:
        # Every overdue secret is snoozed; burn no claim,
        # so the alert resumes the day the snooze ends.
        return None
    if not store.claim_combined_previous_secret_alert(
            db_path, moment.date().isoformat()):
        return None
    verifying = store.previous_secret_verification_allowed(
        previous, since, override, override_until,
        first_seen, now=moment)
    # Consequence and deadline in the alert itself
    # (track BR review): the operator should not need
    # the ops page to know whether removal is safe.
    basis = moment.date() - datetime.timedelta(days=age)
    refuse_after = basis + datetime.timedelta(
        days=store.PREVIOUS_SECRET_REFUSE_DAYS)
    if verifying and override:
        state = (
            "It still verifies form tokens only because "
            "the override holds the window open"
            + (f" until {override_until}."
               if override_until else
               " with no expiry recorded."))
        if not override_until and age > \
                store.PREVIOUS_OVERRIDE_ESCALATION_DAYS:
            state += (
                " The override is long-running: set "
                "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL "
                "to a near date or remove it.")
    elif verifying:
        state = (
            "It still verifies form tokens. Startup "
            f"refuses and verification stops after "
            f"{refuse_after.isoformat()} UTC unless the "
            "override is set, so removal before then is "
            "the clean finish.")
    else:
        state = (
            "It has stopped verifying form tokens past "
            "the fourteen-day limit, so removing it now "
            "breaks nothing that still works.")
    def _key_line(c):
        cutoff = moment.date() + datetime.timedelta(
            days=store.PREVIOUS_SECRET_REFUSE_DAYS
            - c["age_days"])
        if c["age_days"] > \
                store.PREVIOUS_SECRET_REFUSE_DAYS:
            return (
                f"{_slack_text(c['key_id'] or 'previous')} "
                f"({c['age_days']} days, verification "
                "ended)")
        return (
            f"{_slack_text(c['key_id'] or 'previous')} "
            f"({c['age_days']} days, verification ends "
            f"after {cutoff.isoformat()} UTC)")

    named = ", ".join(_key_line(c) for c in candidates)
    snooze_note = ""
    if entry.get("snooze_overridden"):
        snooze_note += (
            " The alert snooze (through "
            f"{entry['snooze_overridden']} UTC) no "
            "longer applies: it covered the final "
            "days only while the override was in "
            "effect, and the override expired"
            + (f" after {override_until} UTC."
               if override_until else ".")
            + " Renewing the override does not "
            "restore the snooze; snooze again from "
            "the ops page if still wanted.")
    if snoozed:
        snooze_note += (
            " Also overdue but snoozed, so not alerting: "
            + ", ".join(
                f"{_slack_text(c['key_id'] or 'previous')} "
                f"({c['age_days']} days, alerts resume "
                f"after {c['snoozed_until']} UTC)"
                for c in snoozed) + ".")
    if len(candidates) > 1 or snoozed:
        intro = (
            "DataWatch operator alert: previous secrets "
            f"{named} are past the seven-day rotation "
            f"window. For the configured one: {state}"
            f"{snooze_note} ")
    else:
        intro = (
            f"DataWatch operator alert: the previous "
            f"secret (key id {_slack_text(key_id)}) has "
            f"been configured for {age} days, past the "
            f"seven-day rotation window. {state}"
            f"{snooze_note} ")
    message = (
        intro + "Remove "
        "DATAWATCH_SECRET_PREVIOUS, "
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID, "
        "DATAWATCH_SECRET_PREVIOUS_SINCE, and any "
        "override together, then restart. Details on "
        "the admin ops page at /admin/ops.")
    payload = {
        "text": message,
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "previous_secret.overdue",
        # Deterministic id so a retry after a lost
        # response can be deduplicated by the receiver.
        "event_id": (
            "previous-secret-overdue-"
            + moment.date().isoformat() + "-"
            + "-".join(c["key_id"] or "previous"
                       for c in candidates)),
        "key_id": key_id,
        "key_ids": [c["key_id"] for c in candidates],
        "age_days": age,
        "verifying": verifying,
        "created_at": store._utc_now(),
    }
    result = _deliver_webhook(url, payload)
    if result["ok"]:
        store.mark_combined_previous_secret_alert_sent(
            db_path, moment.date().isoformat())
    logger.warning(
        "event=previous_secret_overdue_alert age_days=%s "
        "verifying=%s ok=%s", age, verifying, result["ok"])
    return result

def start_scheduler(db_path, interval_seconds=60):
    """Start a daemon thread that runs due checks forever. Never raises."""
    last_purge_day = [None]
    last_alert_hour = [None]

    def _loop():
        while True:
            today = timeutil.utc_now().date()
            if last_purge_day[0] != today:
                last_purge_day[0] = today
                try:
                    purge_support_drafts(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=support_draft_purge_error"
                        " error_type=%s", type(exc).__name__)
                try:
                    purge_previous_secret_sightings(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=previous_secret_sighting_"
                        "purge_error error_type=%s",
                        type(exc).__name__)
                try:
                    purge_expired_signing_overlaps(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=signing_overlap_purge_error"
                        " error_type=%s",
                        type(exc).__name__)
            # Hourly, not daily: a failed delivery retries
            # and a webhook configured mid-day alerts the
            # same day. The claim row keeps it once a day.
            hour = (today.isoformat(),
                    timeutil.utc_now().hour)
            if last_alert_hour[0] != hour:
                last_alert_hour[0] = hour
                # Hourly, not daily (track CC): limiter
                # rows past the fifteen-minute window and
                # expired reservations settle within the
                # hour on an idle system.
                try:
                    purge_ops_reauth_failures(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=ops_reauth_purge_error"
                        " error_type=%s", type(exc).__name__)
                # Hourly resume (track DL): an
                # interrupted overlap purge retries
                # within the hour, bounded, instead
                # of waiting for the next daily run.
                try:
                    retry_interrupted_signing_purge(
                        db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=signing_overlap_purge_"
                        "error error_type=%s",
                        type(exc).__name__)
                try:
                    evaluate_previous_secret_alert(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=previous_secret_alert_error"
                        " error_type=%s", type(exc).__name__)
            try:
                evaluate_freshness(db_path)
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning("event=freshness_tick_error error_type=%s", type(exc).__name__)
            try:
                evaluate_acknowledgement_alerts(db_path)
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning("event=ack_alert_tick_error error_type=%s", type(exc).__name__)
            try:
                evaluate_group_rename_transitions(db_path)
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning("event=rename_transition_tick_error error_type=%s", type(exc).__name__)
            try:
                # Durable queue (track EC): due fetches
                # enqueue with a per-schedule dedupe key
                # and the drain runs them; the same drain
                # recovers webhook/fetch jobs queued
                # before a restart. Direct run stays the
                # fallback if enqueue itself fails.
                try:
                    for schedule in store.list_due_schedules(
                            db_path, store._utc_now()):
                        jobqueue.enqueue(
                            db_path, "fetch",
                            schedule["dataset_id"],
                            {"schedule_id": schedule["id"]},
                            dedupe_key=(
                                "fetch:"
                                + str(schedule["dataset_id"])
                                + ":"
                                + str(schedule["next_run_at"])),
                            max_pending_per_dataset=5)
                    drain_job_queue(db_path)
                    jobqueue.purge(db_path)
                except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                    logger.warning(
                        "event=job_queue_tick_error "
                        "error_type=%s", type(exc).__name__)
                    run_due_checks(db_path)
            except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning("event=scheduler_tick_error error_type=%s", type(exc).__name__)
            time.sleep(interval_seconds)

    thread = None
    try:
        thread = threading.Thread(target=_loop, daemon=True)
        thread.start()
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=scheduler_start_error error_type=%s", type(exc).__name__)
    return thread
