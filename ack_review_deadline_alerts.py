"""Legacy acknowledgement review-deadline alerts.

Extracted from ack_alert_lifecycle.py (track KV). Delivery
stays in monitor: the webhook and email dispatchers are
passed in explicitly, so this leaf never imports
ack_alert_lifecycle, alerts, or monitor. ack_alert_lifecycle
re-exports the moved name; patch ack_review_deadline_alerts
for review-deadline behavior.
"""

import datetime
import logging

import store
from ack_alert_dispatch import _dispatch_ack_lifecycle_alert

# Keep the monitor logger name: log consumers key on it.
logger = logging.getLogger("monitor")


def evaluate_ack_review_deadline_alerts(
    db_path, now, dispatch_webhook, dispatch_email_alert,
):
    """Forced-review deadline for legacy acknowledgements on
    scheduled-only datasets: deadline set one cadence-scaled
    window out (30 days floor) with an alert, warned 7 days
    before, paused at the deadline with an alert until
    explicit limits or a real delivery backfills it, and
    cleared with an alert when the dataset stops being
    scheduled-only. Returns the created alerts."""
    now_iso = now.isoformat()
    created = []
    review_warn_until = (
        now
        + datetime.timedelta(days=store.ACK_REVIEW_WARNING_DAYS)
    ).isoformat()
    for ack in store.acknowledgement_alert_candidates(db_path):
        try:
            if ack["contract_version_id"] != (
                ack["current_contract_version_id"]
            ):
                continue
            if ack["expires_at"] and ack["expires_at"] <= now_iso:
                continue
            if not store.ack_is_legacy(ack):
                continue
            # A rolled-back (declined) acknowledgement is
            # still legacy: forced review reapplies on
            # scheduled-only datasets, so rollback cannot
            # convert review into permanent unlimited cover.
            scheduled_only = bool(
                ack.get("schedule_enabled")
                and not ack.get("source_url")
            )
            group = (
                f"{ack['column_name'] or 'whole file'} "
                f"{ack['rule']}"
            )
            deadline = ack.get("review_deadline_at")
            if deadline is not None and not scheduled_only:
                # The dataset gained a real delivery path
                # (schedule disabled or a source URL set), so
                # the forced-review deadline no longer applies:
                # clear it and say so, instead of pausing an
                # acknowledgement that can now backfill.
                if not store.clear_ack_review_deadline(
                    db_path, ack, now=now
                ):
                    continue
                message = (
                    f"The review deadline on a legacy warning "
                    f"acknowledgement ({group}) was cleared "
                    "because this dataset is no longer "
                    "scheduled-only: a real delivery can now "
                    "record its limits. It stays unlimited "
                    "until that delivery, or set explicit "
                    "limits on the dataset page."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack,
                    "ack_review_deadline_cleared", message,
                    f"ack-review-cleared:{ack['id']}:"
                    f"{deadline[:10]}",
                    dispatch_webhook, dispatch_email_alert,
                )
                if alert is not None:
                    created.append(alert)
                continue
            if deadline is None:
                if not scheduled_only:
                    continue
                # Cadence-scaled: a monthly dataset gets
                # windows that span real deliveries, not a
                # fixed 30 days.
                windows = store.ack_cadence_windows(
                    db_path, ack["dataset_id"]
                )
                review_days = windows["review_days"]
                deadline = (
                    now
                    + datetime.timedelta(days=review_days)
                ).isoformat()
                if not store.set_ack_review_deadline(
                    db_path, ack["id"], deadline,
                    basis=store.cadence_basis_snapshot(
                        windows, "review", now=now
                    ),
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) has no recorded limits and "
                    "this dataset only runs scheduled "
                    "re-checks, so no delivery will record "
                    "them. Review it by "
                    f"{deadline[:10]}: set explicit limits "
                    "on the dataset page, or deliver a real "
                    "file to record them. After that date it "
                    "pauses and those warnings count again "
                    "on scheduled re-checks."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_deadline_set",
                    message,
                    f"ack-review-deadline:{ack['id']}:"
                    f"{deadline[:10]}",
                    dispatch_webhook, dispatch_email_alert,
                )
                if alert is not None:
                    created.append(alert)
                continue
            if deadline <= now_iso:
                if ack.get("review_paused_alerted_at"):
                    continue
                if not store.mark_ack_review_alerted(
                    db_path, ack, "review_paused", now=now
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) reached its review deadline "
                    f"on {deadline[:10]} and is paused: "
                    "those warnings count again on "
                    "scheduled re-checks. Set explicit "
                    "limits on the dataset page, or deliver "
                    "a real file to record them and resume "
                    "it."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_paused",
                    message,
                    f"ack-review-paused:{ack['id']}:"
                    f"{deadline[:10]}",
                    dispatch_webhook, dispatch_email_alert,
                )
                if alert is not None:
                    created.append(alert)
            elif deadline <= review_warn_until:
                if ack.get("review_warned_at"):
                    continue
                if not store.mark_ack_review_alerted(
                    db_path, ack, "review_warned", now=now
                ):
                    continue
                message = (
                    f"A legacy warning acknowledgement "
                    f"({group}) reaches its review deadline "
                    f"on {deadline[:10]}. Set explicit "
                    "limits on the dataset page, or deliver "
                    "a real file to record them, before it "
                    "pauses and those warnings count again "
                    "on scheduled re-checks."
                )
                alert = _dispatch_ack_lifecycle_alert(
                    db_path, ack, "ack_review_warning",
                    message,
                    f"ack-review-warning:{ack['id']}:"
                    f"{deadline[:10]}",
                    dispatch_webhook, dispatch_email_alert,
                )
                if alert is not None:
                    created.append(alert)
        except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
            logger.warning(
                "event=ack_review_error ack_id=%s "
                "error_type=%s",
                ack["id"],
                type(exc).__name__,
            )
    return created
