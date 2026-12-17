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
