"""Alert evaluation wrappers for the monitor facade.

Track RE monitor split: the five alert evaluation wrappers that
used to live inline in monitor.py live here now. Each wrapper
delegates to the alerts module, passing the monitor facade's
current dispatchers. The dispatchers are resolved through the
monitor module object at call time, so patching
monitor.dispatch_webhook or monitor.dispatch_email_alert still
reaches evaluation exactly as before the split. Patch this leaf
for the wrapper bodies themselves; patching a wrapper name on
monitor replaces only the facade attribute (the run_execution
resolvers read monitor globals, so they still see such a patch).

The moved functions pickle under the monitor_alert_wrappers
path, which did not exist before the split; old-path pickles
naming monitor resolve through the monitor re-exports.

Two second-order seams: the helper re-exports are bound in this
leaf, so patching monitor._guard_sentence or
monitor._row_count_alert no longer reaches any leaf-internal
resolution (patch here instead), and this leaf holds a cyclic
back-reference to monitor, so the dispatcher seam depends on
there being a single monitor module identity.
"""

import alerts as _alerts_module

_guard_sentence = _alerts_module._guard_sentence
_row_count_alert = _alerts_module._row_count_alert


def evaluate_alerts(db_path, dataset, result, run_id):
    return _alerts_module.evaluate_alerts(
        db_path, dataset, result, run_id,
        _monitor_module.dispatch_webhook,
        _monitor_module.dispatch_email_alert,
    )


def evaluate_freshness(db_path, now=None):
    return _alerts_module.evaluate_freshness(
        db_path, now,
        dispatch_webhook=_monitor_module.dispatch_webhook,
        dispatch_email_alert=_monitor_module.dispatch_email_alert,
    )


def dispatch_ack_backfill_alerts(
    db_path, dataset, backfilled, run_id
):
    return _alerts_module.dispatch_ack_backfill_alerts(
        db_path, dataset, backfilled, run_id,
        _monitor_module.dispatch_webhook,
        _monitor_module.dispatch_email_alert,
    )


def _dispatch_ack_lifecycle_alert(
    db_path, ack, rule, message, dedupe_key
):
    return _alerts_module._dispatch_ack_lifecycle_alert(
        db_path, ack, rule, message, dedupe_key,
        _monitor_module.dispatch_webhook,
        _monitor_module.dispatch_email_alert,
    )


def evaluate_acknowledgement_alerts(db_path, now=None):
    return _alerts_module.evaluate_acknowledgement_alerts(
        db_path, now,
        dispatch_webhook=_monitor_module.dispatch_webhook,
        dispatch_email_alert=_monitor_module.dispatch_email_alert,
    )


# The monitor import sits after the function definitions on
# purpose: the wrappers resolve monitor's dispatchers through the
# module object at call time, and monitor imports this leaf while
# it is itself still initializing. Do not move this import.
import monitor as _monitor_module  # noqa: E402
