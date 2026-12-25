"""Webhook queue worker loop.

Track SK split: the worker loop moved here from webhook_delivery.
webhook_delivery re-exports _webhook_worker identically, and monitor
re-exports it onward, so callers and thread wiring are unchanged.
The loop delivers through the current deliver function resolved
through the webhook_delivery module object at call time, so the
deliver_resolver installed by monitor (and patches on
webhook_delivery._current_deliver) keep governing worker delivery
exactly as before. Patch target for the worker body is this module.
"""

import logging

import jobqueue
import webhook_guards as _webhook_guards_module
from webhook_delivery_core import (  # noqa: F401
    _record_delivery,
    _signing_secret_for,
)
from webhook_job_exec import _execute_webhook_job  # noqa: F401

# Historical logger name, kept so log filtering is unchanged.
logger = logging.getLogger("monitor")

_note_webhook_outcome = _webhook_guards_module._note_webhook_outcome
_webhook_queue = _webhook_guards_module._webhook_queue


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
                    result = _webhook_delivery_module._current_deliver()(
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


# Resolved at call time through the webhook_delivery module object
# so its deliver_resolver seam governs; this import sits after the
# function definition and must not be reordered to the top, because
# webhook_delivery imports this module during its own initialization.
import webhook_delivery as _webhook_delivery_module  # noqa: E402
