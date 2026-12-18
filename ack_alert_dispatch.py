"""Acknowledgement alert dispatch helpers.

Extracted from ack_alert_lifecycle.py (track JR). Delivery
stays in monitor: the webhook and email dispatchers are passed
in explicitly, so this leaf never imports ack_alert_lifecycle,
alerts, or monitor. ack_alert_lifecycle and alerts re-export
every moved name. Patch where the caller looks the name up:
ack_alert_lifecycle for resident evaluation, alerts for the
monitor wrappers; rebinding this leaf affects neither caller.
"""

import store


def dispatch_ack_backfill_alerts(
    db_path, dataset, backfilled, run_id,
    dispatch_webhook, dispatch_email_alert,
):
    """Alert once per legacy acknowledgement whose guards were
    just recorded from a delivery. Messages carry column, rule,
    and the recorded limits, never the acknowledged value."""
    created = []
    for ack in backfilled or []:
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            f"A legacy warning acknowledgement ({group}) now "
            "has the standard guards recorded from the latest "
            f"delivery: it covers up to {ack['ceiling']} "
            "warnings per delivery"
        )
        if ack.get("deviation_bound") is not None:
            message += (
                ", with a deviation bound of "
                f"{ack['deviation_bound']}"
            )
        message += (
            ", from the next delivery. This delivery was not "
            "checked against any limit: it was judged under "
            "the old unlimited terms, and the limits were "
            "learned from this one file. If this file was not "
            "normal, adjust or roll back the recorded limits. "
            "They are provisional"
        )
        if ack.get("provisional_until"):
            message += f" until {ack['provisional_until'][:10]}"
        message += (
            ": confirm them, adjust them, or roll back to "
            "unlimited on the dataset page. Silence "
            "auto-confirms them with an alert."
        )
        alert_id = store.create_alert(
            db_path,
            ack["dataset_id"],
            run_id,
            "ack_backfilled",
            message,
            dedupe_key=f"ack-backfilled:{ack['id']}",
        )
        if alert_id is None:
            continue
        alert = {
            "id": alert_id,
            "dataset_id": ack["dataset_id"],
            "run_id": run_id,
            "rule": "ack_backfilled",
            "message": message,
            "acknowledged": 0,
        }
        created.append(alert)
        target = {
            "id": ack["dataset_id"],
            "name": ack.get("dataset_name") or dataset["name"],
        }
        dispatch_webhook(db_path, target, alert)
        dispatch_email_alert(db_path, target, alert)
    return created


def _dispatch_ack_lifecycle_alert(
    db_path, ack, rule, message, dedupe_key,
    dispatch_webhook, dispatch_email_alert,
):
    alert_id = store.create_alert(
        db_path, ack["dataset_id"], None, rule, message,
        dedupe_key=dedupe_key,
    )
    if alert_id is None:
        return None
    alert = {
        "id": alert_id,
        "dataset_id": ack["dataset_id"],
        "run_id": None,
        "rule": rule,
        "message": message,
        "acknowledged": 0,
    }
    dataset = {
        "id": ack["dataset_id"],
        "name": ack["dataset_name"],
    }
    dispatch_webhook(db_path, dataset, alert)
    dispatch_email_alert(db_path, dataset, alert)
    return alert
