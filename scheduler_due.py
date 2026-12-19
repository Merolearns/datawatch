"""Due-check running for the scheduled-monitoring loop.

Extracted from scheduler.py (track MF). The scheduler module
and monitor re-export these names identically; patch
scheduler_due.<name> to reach the implementations. Delivery
and run execution stay in monitor; run_due_checks takes them
as explicit parameters, and monitor wrappers pass monitor's
current functions at call time so patching
monitor.evaluate_freshness or monitor.execute_run still
reaches the due-check runner exactly as before the split.
"""

import datetime
import logging

import engine
import netguard
import store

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
