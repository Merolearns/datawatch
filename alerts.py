"""Alert evaluation: run alerts, freshness, acknowledgement lifecycle.

Extracted from monitor.py (track EV). Delivery stays in monitor:
the webhook and email dispatchers are passed in explicitly, so
this leaf never imports monitor and monitor-level patching of the
dispatchers still reaches evaluation. monitor re-exports every
moved name; its public wrappers keep the original signatures.
"""

import datetime
import logging

import engine
import store
import timeutil
from ack_alert_lifecycle import (  # noqa: F401  (re-exported; patch ack_alert_dispatch / ack_alert_lifecycle)
    _dispatch_ack_lifecycle_alert,
    dispatch_ack_backfill_alerts,
    evaluate_acknowledgement_alerts,
)

# Keep the monitor logger name: log consumers key on it, and the
# event names in the moved code are unchanged.
logger = logging.getLogger("monitor")


def _guard_sentence(result):
    """Guard disclosure for alert text, or empty string.
    Counts only: no acknowledged values or group names ever
    ride an alert, webhook, or email."""
    sentence = engine.guard_disclosure(
        result.get("acknowledgement_excess_detail")
    )
    return f" {sentence}" if sentence else ""


def evaluate_alerts(db_path, dataset, result, run_id,
                    dispatch_webhook, dispatch_email_alert):
    """Create alerts for any rule the run broke. Returns the created alerts."""
    rules = store.get_alert_rules(db_path, dataset["id"])
    created = []
    run = store.get_run(db_path, run_id)
    filename = run["filename"] if run else dataset["name"]

    score_below = rules.get("score_below")
    # A warn-only run never pages through the score rule: warnings
    # alert only when the owner set a warnings threshold. Without
    # this, a pre-existing score threshold would page on exactly the
    # noise warning severity exists to silence.
    warn_only = (
        result["summary"]["errors"] == 0
        and result["summary"]["warnings"] > 0
        and rules.get("warnings_above") is None
    )
    if score_below is not None and result["score"] < score_below and not warn_only:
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

    # Warnings alert only when the owner set a warnings threshold;
    # by default a warn-only delivery never pages anyone.
    warnings_above = rules.get("warnings_above")
    if warnings_above is not None and result["summary"]["warnings"] > warnings_above:
        warnings = result["summary"]["warnings"]
        message = (
            f"{warnings} warnings exceeded the limit of {warnings_above}"
            f" on {filename}"
        )
        provisional_excess = result.get(
            "acknowledgement_provisional_excess_warnings", 0
        )
        if provisional_excess:
            message += (
                f". {provisional_excess} of them count again "
                "because provisional recorded acknowledgement "
                "limits were exceeded; those limits were "
                "learned from one delivery and are provisional "
                "until confirmed, adjusted, or rolled back "
                "on the dataset page. If that delivery was "
                "unusual, adjust the limits there"
            )
        message += _guard_sentence(result)
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id, "warnings_above", message
        )
        created.append(
            {
                "id": alert_id,
                "dataset_id": dataset["id"],
                "run_id": run_id,
                "rule": "warnings_above",
                "message": message,
                "acknowledged": 0,
            }
        )

    aggregate_deviation_excess = result.get(
        "acknowledgement_aggregate_deviation_excess_warnings", 0
    )
    if aggregate_deviation_excess:
        cap = result.get(
            "acknowledgement_aggregate_deviation_cap"
        )
        message = (
            "The known differences you acknowledged in "
            f"{filename} add up past the dataset total "
            "absolute deviation limit"
            + (f" of {cap}" if cap else "")
            + f", so the {aggregate_deviation_excess} "
            "largest count as warnings again. Raise or clear "
            "the dataset aggregate deviation cap on the "
            "dataset page; clearing returns to the derived "
            "default, it does not remove the cap."
        ) + _guard_sentence(result)
        alert_id = store.create_alert(
            db_path, dataset["id"], run_id,
            "ack_aggregate_deviation_cap", message,
            dedupe_key=(
                f"ack-agg-dev-cap:{dataset['id']}:{cap}"
            ),
        )
        if alert_id is not None:
            created.append(
                {
                    "id": alert_id,
                    "dataset_id": dataset["id"],
                    "run_id": run_id,
                    "rule": "ack_aggregate_deviation_cap",
                    "message": message,
                    "acknowledged": 0,
                }
            )
    created.extend(_row_count_alert(db_path, dataset, result, run_id))
    for alert in created:
        dispatch_webhook(db_path, dataset, alert, run)
        dispatch_email_alert(db_path, dataset, alert, run)
    return created


def _row_count_alert(db_path, dataset, result, run_id):
    pct = store.get_dataset_settings(db_path, dataset["id"])["row_count_change_pct"]
    previous = store.previous_run(db_path, dataset["id"], run_id)
    if pct is None or previous is None:
        return []
    before, now_rows = previous["total_rows"], result["total_rows"]
    if before > 0:
        change = (now_rows - before) / before * 100
        if abs(change) <= pct:
            return []
        message = (
            f"Row count changed {change:+.1f}% from {before} to {now_rows}"
            f" (limit {pct:g}%)"
        )
    elif now_rows > 0:
        message = f"Row count changed from 0 to {now_rows} (limit {pct:g}%)"
    else:
        return []
    alert_id = store.create_alert(
        db_path, dataset["id"], run_id, "row_count_change", message
    )
    return [
        {
            "id": alert_id,
            "dataset_id": dataset["id"],
            "run_id": run_id,
            "rule": "row_count_change",
            "message": message,
            "acknowledged": 0,
        }
    ]


def evaluate_freshness(db_path, now=None, *,
                       dispatch_webhook, dispatch_email_alert):
    """Alert once per local day for datasets with no delivery by their deadline."""
    now = now or timeutil.utc_now()
    created = []
    for setting in store.list_freshness_settings(db_path):
        dataset_id = setting["dataset_id"]
        try:
            offset_min = setting["freshness_utc_offset_minutes"] or 0
            offset = datetime.timedelta(minutes=offset_min)
            local_now = now + offset
            hour, minute = (int(part) for part in setting["freshness_time"].split(":"))
            deadline_local = local_now.replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if local_now < deadline_local:
                continue
            deadline_utc = deadline_local - offset
            if datetime.datetime.fromisoformat(setting["created_at"]) > deadline_utc:
                continue
            previous_deadline = deadline_utc - datetime.timedelta(days=1)
            if store.latest_delivery_run(
                db_path, dataset_id, previous_deadline.isoformat(), deadline_utc.isoformat()
            ):
                continue
            local_date = deadline_local.date().isoformat()
            sign = "+" if offset_min >= 0 else "-"
            utc_label = f"UTC{sign}{abs(offset_min) // 60:02d}:{abs(offset_min) % 60:02d}"
            message = (
                f"No new data arrived by {setting['freshness_time']} {utc_label}"
                f" on {local_date}."
            )
            alert_id = store.create_alert(
                db_path,
                dataset_id,
                None,
                "freshness_missed",
                message,
                dedupe_key=f"freshness:{dataset_id}:{local_date}",
            )
            if alert_id is None:
                continue
            alert = {
                "id": alert_id,
                "dataset_id": dataset_id,
                "run_id": None,
                "rule": "freshness_missed",
                "message": message,
                "acknowledged": 0,
            }
            created.append(alert)
            dispatch_webhook(
                db_path, {"id": dataset_id, "name": setting["name"]}, alert
            )
            dispatch_email_alert(
                db_path, {"id": dataset_id, "name": setting["name"]}, alert
            )
        except Exception as exc:  # one dataset must not stop the others
            logger.warning(
                "event=freshness_error dataset_id=%s error_type=%s",
                dataset_id,
                type(exc).__name__,
            )
    return created
