"""Shared run execution and the scheduled-monitoring loop.

The manual route and the scheduler both run checks through execute_run, so a
re-check behaves exactly like a manual run.
"""

import datetime
import logging
import profile
import threading
import time

import engine
import redos
import store

logger = logging.getLogger(__name__)


def execute_run(db_path, dataset, text, filename, source="manual"):
    """Run the contract against CSV text and save everything.

    Returns (run_id, validate result). A ValueError from parsing propagates
    to the caller. A PatternUnsafeError from the pattern guard does not
    propagate: the dataset is flagged pattern_blocked and a failed run
    (score 0) is saved instead, so the run page explains what happened.
    Only a later run that passes (zero errors) against the current
    contract version clears the flag, and only an unsafe run against the
    current version sets it; the scheduler never re-runs a blocked
    dataset (see run_due_checks). Every run is pinned to the
    contract version whose snapshot it validated.
    """
    if not dataset.get("current_contract_version_id"):
        # Reload so the contract and the version used by pinning and both
        # block guards come from the same current row.
        dataset = store.get_dataset(db_path, dataset["id"])
    version_id = dataset["current_contract_version_id"]
    rows = engine.parse_csv_text(text)
    try:
        result = engine.validate(rows, dataset["contract"])
    except redos.PatternUnsafeError as exc:
        # Block only when this snapshot is still the current contract.
        store.set_pattern_blocked(
            db_path, dataset["id"], True, contract_version_id=version_id
        )
        message = (
            f"Pattern for column {exc.column!r} is unsafe: {exc}. "
            "The dataset is blocked from scheduled runs. Edit the contract "
            "to use a simpler pattern, then run a fresh check that passes."
        )
        result = {
            "score": 0.0,
            "passed": False,
            "total_rows": len(rows),
            "checks_run": 0,
            "violations": [
                {
                    "row": None,
                    "column": exc.column,
                    "rule": "pattern",
                    "severity": "error",
                    "message": message,
                    "value": None,
                }
            ],
            "column_stats": {},
            "summary": {"errors": 1, "warnings": 0},
        }
        run_id = store.save_run(
            db_path, dataset["id"], filename, result, profile=None,
            source=source, contract_version_id=version_id,
        )
        store.set_last_csv(db_path, dataset["id"], text, filename)
        evaluate_alerts(db_path, dataset, result, run_id)
        return run_id, result
    columns = profile.profile_columns(rows, dataset["contract"])
    run_id = store.save_run(
        db_path, dataset["id"], filename, result, profile=columns,
        source=source, contract_version_id=version_id,
    )
    store.set_last_csv(db_path, dataset["id"], text, filename)
    if result["passed"]:
        # Unblock only when this snapshot is still the current contract.
        store.set_pattern_blocked(
            db_path, dataset["id"], False, contract_version_id=version_id
        )
    evaluate_alerts(db_path, dataset, result, run_id)
    return run_id, result


def evaluate_alerts(db_path, dataset, result, run_id):
    """Create alerts for any rule the run broke. Returns the created alerts."""
    rules = store.get_alert_rules(db_path, dataset["id"])
    created = []
    run = store.get_run(db_path, run_id)
    filename = run["filename"] if run else dataset["name"]

    score_below = rules.get("score_below")
    if score_below is not None and result["score"] < score_below:
        message = (
            f"Score {result['score']} fell below {score_below} on {filename}"
        )
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "score_below", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "score_below",
                "message": message,
                "acknowledged": 0,
            }
        )

    errors_above = rules.get("errors_above")
    if errors_above is not None and result["summary"]["errors"] > errors_above:
        errors = result["summary"]["errors"]
        message = (
            f"{errors} errors exceeded the limit of {errors_above} on {filename}"
        )
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "errors_above", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "errors_above",
                "message": message,
                "acknowledged": 0,
            }
        )

    return created


def _add_minutes(iso, minutes):
    when = datetime.datetime.fromisoformat(iso)
    return (when + datetime.timedelta(minutes=minutes)).isoformat()


def run_due_checks(db_path, now=None):
    """Run every due schedule once. Returns the runs actually made."""
    if now is None:
        now = store._utc_now()
    made = []

    for schedule in store.list_due_schedules(db_path, now):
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
            stored = store.get_last_csv(db_path, dataset_id)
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
                source="scheduled",
            )
            store.touch_schedule(
                db_path, schedule["id"], now, next_run_at
            )
            made.append({"dataset_id": dataset_id, "run_id": run_id})
            logger.info("event=scheduled_run dataset_id=%s run_id=%s", dataset_id, run_id)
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
            except Exception as touch_exc:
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
    except Exception as exc:
        logger.warning("event=retention_list_error error_type=%s", type(exc).__name__)
        return
    for dataset_id in dataset_ids:
        try:
            store.prune_runs(db_path, dataset_id, now=now)
        except Exception as exc:
            logger.warning(
                "event=retention_skip dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )


def start_scheduler(db_path, interval_seconds=60):
    """Start a daemon thread that runs due checks forever. Never raises."""

    def _loop():
        while True:
            try:
                run_due_checks(db_path)
            except Exception as exc:
                logger.warning("event=scheduler_tick_error error_type=%s", type(exc).__name__)
            time.sleep(interval_seconds)

    thread = None
    try:
        thread = threading.Thread(target=_loop, daemon=True)
        thread.start()
    except Exception as exc:
        logger.warning("event=scheduler_start_error error_type=%s", type(exc).__name__)
    return thread
