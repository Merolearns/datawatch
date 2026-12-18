"""Webhook delivery: payloads, signing, queue worker, dispatch.

Track GA monitor split: this leaf owns webhook delivery. monitor
re-exports every name here identically, so callers are unchanged.
Patch target for delivery internals is this module; monitor wires
deliver_resolver so patching monitor._deliver_webhook still reaches
the sync, queued-worker, and test-send paths exactly as before.
"""

import json
import logging
import os
import queue
import threading
import time
import uuid

import jobqueue
import netguard
import store
import webhook_guards as _webhook_guards_module
from webhook_payload import (  # noqa: F401
    _slack_text,
    public_origin,
    webhook_payload,
    webhook_signature_headers,
    webhook_test_payload,
)

# Historical logger name, kept so log filtering is unchanged.
logger = logging.getLogger("monitor")

_webhook_workers = []
_webhook_lock = threading.Lock()

# Guard state and admission live in webhook_guards (track ET);
# alias the same objects here.
_note_webhook_outcome = _webhook_guards_module._note_webhook_outcome
_release_probe_persisted = (
    _webhook_guards_module._release_probe_persisted)
_webhook_admit = _webhook_guards_module._webhook_admit
_webhook_guard_lock = _webhook_guards_module._webhook_guard_lock
_webhook_probe_until = _webhook_guards_module._webhook_probe_until
_webhook_queue = _webhook_guards_module._webhook_queue

# Set by monitor: a zero-arg callable returning the current
# monitor._deliver_webhook, so test patches on monitor keep working.
deliver_resolver = None

# Set by monitor: returns the current monitor.run_due_checks, so
# queued fetch jobs keep the scheduler wrapper and its patch seams.
fetch_resolver = None


def _current_deliver():
    if deliver_resolver is not None:
        return deliver_resolver()
    return _deliver_webhook


def _current_fetch():
    if fetch_resolver is not None:
        return fetch_resolver()
    raise RuntimeError("fetch_resolver is not wired")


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
            result = _current_deliver()(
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
                _current_fetch()(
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
                    result = _current_deliver()(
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
                result = _current_deliver()(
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
        result = _current_deliver()(
            url, webhook_test_payload(dataset),
            signing_secret=secrets)
    _note_webhook_outcome(
        db_path, dataset["id"], result, bypass=True)
    _record_delivery(db_path, dataset["id"], None, True, result)
    return result
