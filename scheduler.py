"""Scheduled-monitoring loop and housekeeping purges.

Extracted from monitor.py (track EY). Delivery and run execution
stay in monitor; the functions that need them take them as explicit
parameters, and monitor wrappers pass monitor's current functions at
call time so patching monitor.evaluate_freshness or monitor.execute_run
still reaches the scheduler exactly as before the split.
"""

import logging
import threading
import time

import jobqueue
import store
import timeutil

logger = logging.getLogger("monitor")


# Track MF: due-check running lives in scheduler_due;
# re-exported identically so monitor and direct callers keep
# resolving the same objects. Patch scheduler_due.<name>
# for the implementations.
from scheduler_due import (  # noqa: E402,F401
    _add_minutes,
    _retention_cleanup,
    run_due_checks,
)


# Track IB: housekeeping purges live in scheduler_purges;
# re-exported identically so monitor and the loop below keep
# resolving the same objects. Patch scheduler_purges.<name>
# for the implementations.
from scheduler_purges import (  # noqa: E402,F401
    purge_expired_signing_overlaps,
    purge_ops_reauth_failures,
    purge_previous_secret_sightings,
    purge_support_drafts,
    retry_interrupted_signing_purge,
)


# Track IX: the previous-secret overdue alert lives in
# scheduler_secret_alert; re-exported identically so monitor
# and the loop below keep resolving the same object. Patch
# scheduler_secret_alert.evaluate_previous_secret_alert for
# the implementation.
from scheduler_secret_alert import (  # noqa: E402,F401
    evaluate_previous_secret_alert,
)


def start_scheduler(db_path, interval_seconds=60, *, evaluate_freshness, evaluate_acknowledgement_alerts, evaluate_group_rename_transitions, drain_job_queue, run_due_checks, evaluate_previous_secret_alert):  # noqa: F811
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
