"""Webhook test send: the synchronous owner-triggered delivery.

Track QH webhook delivery split: this leaf owns send_test_webhook.
webhook_delivery re-exports it identically and monitor re-exports it
onward, so callers are unchanged. Patch target for test-send
internals is this module.

The deliver callable is resolved through the webhook_delivery
module object at call time, so the deliver_resolver wiring monitor
installs on webhook_delivery (and test patches on
monitor._deliver_webhook flowing through it) keeps governing the
test send exactly as before. The webhook_delivery import therefore
sits after the function definition; do not move it to the top.
"""

import store
from webhook_admission import _webhook_admit  # noqa: F401
from webhook_breaker_outcome import _note_webhook_outcome  # noqa: F401
from webhook_delivery_core import (  # noqa: F401
    _record_delivery,
    _signing_secret_for,
)
from webhook_payload import webhook_test_payload  # noqa: F401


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
        result = _webhook_delivery_module._current_deliver()(
            url, webhook_test_payload(dataset),
            signing_secret=secrets)
    _note_webhook_outcome(
        db_path, dataset["id"], result, bypass=True)
    _record_delivery(db_path, dataset["id"], None, True, result)
    return result


# Resolved at call time through the module object so webhook_delivery's
# deliver_resolver seam governs; see the module docstring.
import webhook_delivery as _webhook_delivery_module  # noqa: E402
