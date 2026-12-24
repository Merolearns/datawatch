"""Freshness alert evaluation: one alert per local day per dataset
whose delivery missed its deadline.

Extracted from alerts.py (track PT). alerts re-exports
evaluate_freshness identically, and monitor keeps calling it
through alerts, so monitor-level patching of the dispatchers
still reaches evaluation. Patch alerts_freshness for freshness
behavior; patching alerts.evaluate_freshness only replaces the
re-export. Delivery stays with the caller: the webhook and
email dispatchers are passed in explicitly, so this leaf never
imports monitor or alerts. The same applies to the leaf's
collaborators: patch alerts_freshness.store or
alerts_freshness.timeutil to change what evaluation reads;
patching the alerts bindings no longer reaches this code.
"""

import datetime
import logging

import store
import timeutil

# Keep the monitor logger name: log consumers key on it, and the
# event names in the moved code are unchanged.
logger = logging.getLogger("monitor")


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
