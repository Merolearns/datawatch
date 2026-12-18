"""Scheduled-monitoring loop and housekeeping purges.

Extracted from monitor.py (track EY). Delivery and run execution
stay in monitor; the functions that need them take them as explicit
parameters, and monitor wrappers pass monitor's current functions at
call time so patching monitor.evaluate_freshness or monitor.execute_run
still reaches the scheduler exactly as before the split.
"""

import datetime
import logging
import threading
import time

import engine
import jobqueue
import netguard
import store
import timeutil

logger = logging.getLogger("monitor")


def _add_minutes(iso, minutes):
    when = datetime.datetime.fromisoformat(iso)
    return (when + datetime.timedelta(minutes=minutes)).isoformat()


def run_due_checks(db_path, now=None, only_dataset_id=None, *, execute_run, fetch_slot, fetched_file):
    """Run every due schedule once. Returns the runs actually made.

    only_dataset_id scopes the run to one dataset: the
    durable fetch job path (track EC)."""
    if now is None:
        now = store._utc_now()
    made = []

    for schedule in store.list_due_schedules(db_path, now):
        if only_dataset_id is not None and \
                schedule["dataset_id"] != only_dataset_id:
            continue
        dataset_id = schedule["dataset_id"]
        interval = schedule["interval_minutes"]
        next_run_at = _add_minutes(now, interval)
        try:
            if store.is_pattern_blocked(db_path, dataset_id):
                # Quarantined after a pattern timeout: the scheduler must
                # never re-run it. Keep the schedule moving so it does not
                # spin every tick; a manual run is the only unblock path.
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
                continue
            settings = store.get_dataset_settings(db_path, dataset_id)
            source_url = settings["source_url"]
            xlsx_bytes = json_bytes = None
            source_encoding = None
            if source_url:
                # A failed fetch raises into the except below: no run is
                # made and the schedule still moves forward.
                with fetch_slot() as admitted:
                    if not admitted:
                        continue
                    # Host-bound: never send a header saved for a
                    # different source host.
                    header = store.bound_source_header(settings)
                    body, content_type = netguard.fetch_https_file(
                        source_url, extra_header=header
                    )
                text, table_bytes, filename, kind, source_encoding = (
                    fetched_file(body, content_type)
                )
                if kind == "xlsx":
                    xlsx_bytes = table_bytes
                elif kind in ("json", "ndjson"):
                    json_bytes = table_bytes
                stored = {"text": text, "filename": filename}
                source = "url"
            else:
                stored = store.get_last_csv(db_path, dataset_id)
                source = "scheduled"
            if stored is None:
                # Nothing to re-check yet; move the next run forward so the
                # schedule does not spin every tick.
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
                continue
            dataset = store.get_dataset(db_path, dataset_id)
            run_id, _result = execute_run(
                db_path, dataset, stored["text"], stored["filename"],
                source=source, xlsx_bytes=xlsx_bytes, json_bytes=json_bytes,
                source_encoding=source_encoding,
            )
            store.touch_schedule(
                db_path, schedule["id"], now, next_run_at
            )
            made.append({"dataset_id": dataset_id, "run_id": run_id})
            logger.info("event=scheduled_run dataset_id=%s run_id=%s", dataset_id, run_id)
        except engine.ValidationBusy:
            # Leave the schedule due so the next tick can retry. The
            # validation gate is nonblocking with two slots shared by
            # manual, API, checker, and scheduled work, so a busy gate
            # delays a due check to a later tick instead of queueing it
            # behind long validations; the schedule stays due and is
            # retried every tick until a slot frees. A check can be
            # delayed while both slots stay busy, but it is never
            # dropped and never blocks a request thread waiting.
            continue
        except store.QuotaExceeded:
            # The account is at a beta quota. Move the schedule forward
            # so it does not spin every tick; checks resume once the
            # account is back under quota and the next interval arrives.
            logger.warning(
                "event=scheduler_quota_skip dataset_id=%s", dataset_id
            )
            try:
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
            except Exception as touch_exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                logger.warning(
                    "event=scheduler_touch_error dataset_id=%s error_type=%s",
                    dataset_id,
                    type(touch_exc).__name__,
                )
        except Exception as exc:  # one dataset must not stop the others
            logger.warning(
                "event=scheduler_skip dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )
            try:
                store.touch_schedule(
                    db_path,
                    schedule["id"],
                    schedule["last_run_at"],
                    next_run_at,
                )
            except Exception as touch_exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
                # The schedule stays overdue and retries next tick; log it
                # instead of swallowing so the churn is visible.
                logger.warning(
                    "event=scheduler_touch_error dataset_id=%s error_type=%s",
                    dataset_id,
                    type(touch_exc).__name__,
                )

    _retention_cleanup(db_path, now)
    return made


def _retention_cleanup(db_path, now):
    """Apply each dataset's retention rule, blocked or not, with or without
    a schedule. One failing dataset must not stop the others."""
    try:
        dataset_ids = store.list_retention_dataset_ids(db_path)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning("event=retention_list_error error_type=%s", type(exc).__name__)
        return
    for dataset_id in dataset_ids:
        try:
            store.prune_runs(db_path, dataset_id, now=now)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            logger.warning(
                "event=retention_skip dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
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
