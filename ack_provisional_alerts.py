"""Provisional backfill acknowledgement alerts.

Extracted from ack_alert_lifecycle.py (track SU). Delivery
stays in monitor: the webhook and email dispatchers are
passed in explicitly, so this leaf never imports
ack_alert_lifecycle, alerts, or monitor. ack_alert_lifecycle
re-exports the moved name; patch ack_provisional_alerts for
provisional backfill alert behavior.
"""

import logging

import store
from ack_alert_dispatch import _dispatch_ack_lifecycle_alert

# Keep the monitor logger name: log consumers key on it.
logger = logging.getLogger("monitor")


def dispatch_provisional_backfill_alerts(
    db_path, now, dispatch_webhook, dispatch_email_alert,
):
    """Auto-confirm provisional backfilled guards whose
    review window passed, alerting once per acknowledgement,
    and remind about provisional guards whose window is about
    to close. Messages carry column and rule only, never the
    acknowledged value or note. Returns the created alerts."""
    created = []
    try:
        auto_confirmed = (
            store.confirm_expired_provisional_backfills(
                db_path, now=now
            )
        )
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=ack_auto_confirm_error error_type=%s",
            type(exc).__name__,
        )
        auto_confirmed = []
    for ack in auto_confirmed:
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            f"The provisional recorded limits on a warning "
            f"acknowledgement ({group}) were auto-confirmed "
            "after the review window: it covers up to "
            f"{ack['ceiling']} warnings per delivery"
        )
        if ack.get("deviation_bound") is not None:
            message += (
                ", with a deviation bound of "
                f"{ack['deviation_bound']}"
            )
        message += (
            ". Raise the limits or revoke it on the dataset "
            "page."
        )
        alert = _dispatch_ack_lifecycle_alert(
            db_path, ack, "ack_backfill_auto_confirmed",
            message, f"ack-auto-confirmed:{ack['id']}",
            dispatch_webhook, dispatch_email_alert,
        )
        if alert is not None:
            created.append(alert)
    for ack in store.provisional_backfills_expiring(
        db_path, now=now
    ):
        group = (
            f"{ack['column_name'] or 'whole file'} {ack['rule']}"
        )
        message = (
            "Reminder: the provisional recorded limits on a "
            f"warning acknowledgement ({group}) auto-confirm "
            f"on {ack['backfill_provisional_until'][:10]} if "
            "you do nothing. They were learned from one "
            "delivery; confirm, adjust, or roll them back on "
            "the dataset page before then if that delivery "
            "was not normal."
        )
        alert = _dispatch_ack_lifecycle_alert(
            db_path, ack, "ack_backfill_provisional_reminder",
            message,
            "ack-provisional-reminder:"
            f"{ack['id']}:{ack['backfill_provisional_until']}",
            dispatch_webhook, dispatch_email_alert,
        )
        if alert is not None:
            created.append(alert)
    return created
