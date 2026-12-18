"""Webhook delivery core: signing lookup, HTTP attempt, log.

Track JS webhook delivery split: this leaf owns the delivery
core moved verbatim from webhook_delivery, which re-exports
every name here identically so callers are unchanged. Patch
target for these internals is this module.
"""

import json
import logging
import time
import uuid

import netguard
import store
from webhook_payload import webhook_signature_headers

# Historical logger name, kept so log filtering is unchanged.
logger = logging.getLogger("monitor")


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
