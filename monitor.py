"""Shared run execution and the scheduled-monitoring loop.

The manual route and the scheduler both run checks through execute_run, so a
re-check behaves exactly like a manual run.
"""

import hashlib
import hmac
import json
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

import alerts as _alerts_module
import scheduler as _scheduler_module
import engine
import jobqueue
import mailer
import netguard
import redos
import store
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
