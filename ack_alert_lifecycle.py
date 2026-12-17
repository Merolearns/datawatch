"""Acknowledgement lifecycle alert dispatch.

Extracted from alerts.py (track HN). Delivery stays in monitor:
the webhook and email dispatchers are passed in explicitly, so
this leaf never imports alerts or monitor. alerts re-exports
every moved name; patch ack_alert_lifecycle for moved behavior.
"""

import datetime
import logging

import store
import timeutil

# Keep the monitor logger name: log consumers key on it.
logger = logging.getLogger("monitor")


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


def evaluate_acknowledgement_alerts(
    db_path, now=None, *,
    dispatch_webhook, dispatch_email_alert,
):
    """Alert once per acknowledgement lifecycle event: expiring
    within the warning window, expired, or reactivated by a
    contract change. Dedupe is persisted on the acknowledgement
    row, so repeat ticks never re-alert. Expiry and reactivation
    alert only when observed within the recent window, so
    acknowledgements that ended before this shipped do not flood
    on the first tick; the marker and audit entry still record
    that the end was observed. Messages carry column and rule
    only, never the acknowledged value or note.

    The same tick auto-confirms provisional backfilled guards
    whose review window passed, and runs the forced-review
    deadline for legacy acknowledgements on scheduled-only
    datasets: deadline set one cadence-scaled window out
    (30 days floor) with an alert, warned 7 days before,
    paused at the deadline with an alert until explicit
    limits or a real delivery backfills it, and cleared with
    an alert when the dataset stops being scheduled-only.
    Archived datasets are excluded throughout."""
    now = now or timeutil.utc_now()
    now_iso = now.isoformat()
    created = []
    try:
        store.expire_orphan_refill_slots(db_path, now=now)
    except Exception as exc:  # noqa: BLE001 - deliberate: one failure must not stop the others
        logger.warning(
            "event=refill_slot_expiry_error error_type=%s",
            type(exc).__name__,
        )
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
    warn_until = (
        now + datetime.timedelta(days=store.ACK_EXPIRY_WARNING_DAYS)
    ).isoformat()
    recent_from = (
        now - datetime.timedelta(days=store.ACK_ALERT_RECENT_DAYS)
    ).isoformat()
    for ack in store.acknowledgement_alert_candidates(db_path):
        try:
            kind = None
            message = None
            group = (
                f"{ack['column_name'] or 'whole file'} {ack['rule']}"
            )
            if ack["contract_version_id"] != (
                ack["current_contract_version_id"]
            ):
                if ack["reactivated_alerted_at"]:
                    continue
                kind = "reactivated"
                version_at = ack["current_version_created_at"] or ""
                if version_at > recent_from:
                    message = (
                        f"A warning acknowledgement ({group}) was "
                        "reactivated by a contract change. Those "
                        "warnings count again from the next run. "
                        "Review it on the dataset page."
                    )
            elif ack["expires_at"] and ack["expires_at"] <= now_iso:
                if ack["expired_alerted_at"]:
                    continue
                kind = "expired"
                if ack["expires_at"] > recent_from:
                    message = (
                        f"A warning acknowledgement ({group}) has "
                        "expired. Those warnings count again from "
                        "the next run. Review or renew it on the "
                        "dataset page."
                    )
            elif ack["expires_at"] and ack["expires_at"] <= warn_until:
                if ack["expiry_alerted_at"]:
                    continue
                kind = "expiring"
                message = (
                    f"A warning acknowledgement ({group}) expires "
                    f"on {ack['expires_at'][:10]}. After that, "
                    "those warnings count again. Renew it on the "
                    "dataset page to keep them acknowledged."
                )
            if kind is None:
                continue
            if not store.mark_acknowledgement_alerted(
                db_path, ack, kind, now=now
            ):
                continue
            if message is None:
                continue
            # Dedupe per event instance: a renewed acknowledgement
            # expires on a new date and must warn again, and a
            # reactivation is tied to the version that caused it.
            discriminator = (
                ack["current_contract_version_id"]
                if kind == "reactivated"
                else (ack["expires_at"] or "")[:10]
            )
            alert_id = store.create_alert(
                db_path,
                ack["dataset_id"],
                None,
                f"ack_{kind}",
                message,
                dedupe_key=f"ack-{kind}:{ack['id']}:{discriminator}",
            )
            if alert_id is None:
                continue
            alert = {
                "id": alert_id,
                "dataset_id": ack["dataset_id"],
                "run_id": None,
                "rule": f"ack_{kind}",
                "message": message,
                "acknowledged": 0,
            }
            created.append(alert)
            dataset = {
                "id": ack["dataset_id"],
                "name": ack["dataset_name"],
            }
            dispatch_webhook(db_path, dataset, alert)
            dispatch_email_alert(db_path, dataset, alert)
        except Exception as exc:  # one ack must not stop the others
            logger.warning(
                "event=ack_alert_error ack_id=%s error_type=%s",
                ack["id"],
                type(exc).__name__,
            )
    return created
