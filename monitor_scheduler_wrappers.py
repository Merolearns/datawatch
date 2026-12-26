"""Scheduler entry wrappers for the monitor facade.

Extracted from monitor.py (track TI). The three wrappers keep the
signatures monitor has always exposed and delegate to the scheduler
module, passing monitor's current functions at call time. Every
collaborator is resolved through the monitor module object when the
wrapper runs, never at import time, so patching
monitor.run_due_checks, monitor.evaluate_freshness,
monitor.execute_run, monitor._deliver_webhook, or any other monitor
global reaches these wrappers exactly as it did when the bodies
lived in monitor itself. The start_scheduler lambdas resolve the
same way on every call, so a patch applied after the scheduler
thread starts still reaches the loop.

Patch asymmetry: patch monitor for the seams above (they govern
these wrappers); patching a name on this leaf replaces only the
leaf attribute and does not rebind the monitor facade binding that
callers resolve (zero existing patch sites on the leaf names,
grep-verified). The moved functions pickle under the
monitor_scheduler_wrappers path, which did not exist before;
old-path pickles resolve through the monitor re-export, and no
persisted function pickles are known in the app.
"""

import scheduler as _scheduler_module


def evaluate_previous_secret_alert(db_path, now=None, **kwargs):
    return _scheduler_module.evaluate_previous_secret_alert(
        db_path, now=now, _slack_text=_monitor_module._slack_text,
        _deliver_webhook=_monitor_module._deliver_webhook, **kwargs)


def run_due_checks(db_path, now=None, only_dataset_id=None):
    return _scheduler_module.run_due_checks(
        db_path, now=now, only_dataset_id=only_dataset_id,
        execute_run=_monitor_module.execute_run,
        fetch_slot=_monitor_module.fetch_slot,
        fetched_file=_monitor_module.fetched_file)


def start_scheduler(db_path, interval_seconds=60):
    # Lambdas resolve monitor globals on every tick, so patching
    # monitor.evaluate_freshness or monitor.run_due_checks after
    # the thread starts still reaches the loop, as before.
    return _scheduler_module.start_scheduler(
        db_path, interval_seconds=interval_seconds,
        evaluate_freshness=lambda *a, **k: (
            _monitor_module.evaluate_freshness(*a, **k)),
        evaluate_acknowledgement_alerts=lambda *a, **k: (
            _monitor_module.evaluate_acknowledgement_alerts(
                *a, **k)),
        evaluate_group_rename_transitions=lambda *a, **k: (
            _monitor_module.evaluate_group_rename_transitions(
                *a, **k)),
        drain_job_queue=lambda *a, **k: (
            _monitor_module.drain_job_queue(*a, **k)),
        run_due_checks=lambda *a, **k: (
            _monitor_module.run_due_checks(*a, **k)),
        evaluate_previous_secret_alert=lambda *a, **k: (
            _monitor_module.evaluate_previous_secret_alert(
                *a, **k)))


# Resolved at call time through the monitor module object so the
# wrappers always pass monitor's current globals, preserving every
# monitor patch seam. This import sits after the function
# definitions because monitor imports this leaf while monitor itself
# is still initializing; do not move it to the top.
import monitor as _monitor_module  # noqa: E402
