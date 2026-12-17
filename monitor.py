"""Shared run execution and the scheduled-monitoring loop.

The manual route and the scheduler both run checks through execute_run, so a
re-check behaves exactly like a manual run.
"""

import logging
import profile
import threading
import time  # noqa: F401  (monitor.time patch seam)
from contextlib import contextmanager

import alerts as _alerts_module
import scheduler as _scheduler_module
import engine
import mailer
import redos
import store
import webhook_delivery as _webhook_delivery_module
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

# Track GA monitor split: webhook delivery lives in a leaf module;
# re-exported here so every existing caller is unchanged. The
# resolver keeps patching monitor._deliver_webhook effective on the
# sync, queued-worker, and test-send paths.
public_origin = _webhook_delivery_module.public_origin
_slack_text = _webhook_delivery_module._slack_text
webhook_payload = _webhook_delivery_module.webhook_payload
webhook_signature_headers = (
    _webhook_delivery_module.webhook_signature_headers)
_signing_secret_for = _webhook_delivery_module._signing_secret_for
_deliver_webhook = _webhook_delivery_module._deliver_webhook
_record_delivery = _webhook_delivery_module._record_delivery
_execute_webhook_job = _webhook_delivery_module._execute_webhook_job
drain_job_queue = _webhook_delivery_module.drain_job_queue
_webhook_worker = _webhook_delivery_module._webhook_worker
dispatch_webhook = _webhook_delivery_module.dispatch_webhook
webhook_test_payload = _webhook_delivery_module.webhook_test_payload
send_test_webhook = _webhook_delivery_module.send_test_webhook
_webhook_workers = _webhook_delivery_module._webhook_workers
_webhook_lock = _webhook_delivery_module._webhook_lock
_webhook_delivery_module.deliver_resolver = (
    lambda: globals()["_deliver_webhook"])
_webhook_delivery_module.fetch_resolver = (
    lambda: globals()["run_due_checks"])

# Track EV monitor split: alert evaluation lives in a leaf module.
# Private helpers re-export identically; public wrappers keep the
# original signatures and pass monitor's current dispatchers, so
# patching monitor.dispatch_webhook or dispatch_email_alert still
# reaches evaluation exactly as before the split.
_guard_sentence = _alerts_module._guard_sentence
_row_count_alert = _alerts_module._row_count_alert


def evaluate_alerts(db_path, dataset, result, run_id):
    return _alerts_module.evaluate_alerts(
        db_path, dataset, result, run_id,
        dispatch_webhook, dispatch_email_alert,
    )


def evaluate_freshness(db_path, now=None):
    return _alerts_module.evaluate_freshness(
        db_path, now,
        dispatch_webhook=dispatch_webhook,
        dispatch_email_alert=dispatch_email_alert,
    )


def dispatch_ack_backfill_alerts(
    db_path, dataset, backfilled, run_id
):
    return _alerts_module.dispatch_ack_backfill_alerts(
        db_path, dataset, backfilled, run_id,
        dispatch_webhook, dispatch_email_alert,
    )


def _dispatch_ack_lifecycle_alert(
    db_path, ack, rule, message, dedupe_key
):
    return _alerts_module._dispatch_ack_lifecycle_alert(
        db_path, ack, rule, message, dedupe_key,
        dispatch_webhook, dispatch_email_alert,
    )


def evaluate_acknowledgement_alerts(db_path, now=None):
    return _alerts_module.evaluate_acknowledgement_alerts(
        db_path, now,
        dispatch_webhook=dispatch_webhook,
        dispatch_email_alert=dispatch_email_alert,
    )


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


# Track EY monitor split: scheduler and housekeeping purges live in
# a leaf module. Private helpers re-export identically; public
# wrappers keep the original signatures and pass monitor's current
# functions, so patching monitor.evaluate_freshness still reaches
# the scheduler exactly as before the split.
_add_minutes = _scheduler_module._add_minutes
_retention_cleanup = _scheduler_module._retention_cleanup
purge_support_drafts = _scheduler_module.purge_support_drafts
purge_expired_signing_overlaps = (
    _scheduler_module.purge_expired_signing_overlaps)
retry_interrupted_signing_purge = (
    _scheduler_module.retry_interrupted_signing_purge)
purge_ops_reauth_failures = (
    _scheduler_module.purge_ops_reauth_failures)
purge_previous_secret_sightings = (
    _scheduler_module.purge_previous_secret_sightings)
def evaluate_previous_secret_alert(db_path, now=None, **kwargs):
    return _scheduler_module.evaluate_previous_secret_alert(
        db_path, now=now, _slack_text=_slack_text,
        _deliver_webhook=_deliver_webhook, **kwargs)


def run_due_checks(db_path, now=None, only_dataset_id=None):
    return _scheduler_module.run_due_checks(
        db_path, now=now, only_dataset_id=only_dataset_id,
        execute_run=execute_run, fetch_slot=fetch_slot,
        fetched_file=fetched_file)


def start_scheduler(db_path, interval_seconds=60):
    # Lambdas resolve monitor globals on every tick, so patching
    # monitor.evaluate_freshness or monitor.run_due_checks after
    # the thread starts still reaches the loop, as before.
    return _scheduler_module.start_scheduler(
        db_path, interval_seconds=interval_seconds,
        evaluate_freshness=lambda *a, **k: evaluate_freshness(
            *a, **k),
        evaluate_acknowledgement_alerts=lambda *a, **k: (
            evaluate_acknowledgement_alerts(*a, **k)),
        evaluate_group_rename_transitions=lambda *a, **k: (
            evaluate_group_rename_transitions(*a, **k)),
        drain_job_queue=lambda *a, **k: drain_job_queue(
            *a, **k),
        run_due_checks=lambda *a, **k: run_due_checks(*a, **k))
