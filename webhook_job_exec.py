"""Webhook job execution: durable queue worker and drain.

Track LL webhook delivery split: this leaf owns running one
durable webhook job and draining the durable job queue, moved
verbatim from webhook_delivery, which re-exports both names
identically so callers are unchanged. Patch target for these
internals is this module.

The deliver and fetch callables still resolve through
webhook_delivery: webhook_delivery sets current_deliver and
current_fetch below to its own resolver functions at import, so
monitor's deliver_resolver and fetch_resolver patch seams keep
governing the job paths exactly as before. The fallbacks mirror
webhook_delivery's own resolver behavior when nothing is wired.
"""

import logging

import jobqueue
import webhook_guards as _webhook_guards_module
from webhook_delivery_core import (
    _deliver_webhook,
    _record_delivery,
    _signing_secret_for,
)

# Historical logger name, kept so log filtering is unchanged.
logger = logging.getLogger("monitor")

# Guard outcome recording lives in webhook_guards (track ET);
# alias the same object webhook_delivery aliases.
_note_webhook_outcome = _webhook_guards_module._note_webhook_outcome

# Set by webhook_delivery: its _current_deliver and
# _current_fetch functions, so test patches on monitor keep
# working through the resolvers webhook_delivery owns.
current_deliver = None
current_fetch = None


def _current_deliver():
    if current_deliver is not None:
        return current_deliver()
    return _deliver_webhook


def _current_fetch():
    if current_fetch is not None:
        return current_fetch()
    raise RuntimeError("fetch_resolver is not wired")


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
