"""Scheduled-monitoring loop and housekeeping purges.

Extracted from monitor.py (track EY). Delivery and run execution
stay in monitor; the functions that need them take them as explicit
parameters, and monitor wrappers pass monitor's current functions at
call time so patching monitor.evaluate_freshness or monitor.execute_run
still reaches the scheduler exactly as before the split.
"""

import datetime
import logging
import os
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


def purge_support_drafts(db_path):
    """Delete expired support drafts, logging count only.

    Track BQ: discarded versions past their undo window and
    live versions past their expiry used to linger until the
    next admin page load. The scheduler now purges daily.
    """
    import pilot

    count = pilot.purge_expired_drafts(db_path)
    if count:
        logger.info(
            "event=support_draft_purge count=%s", count)
    return count


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Daily overlap purge (track DF): previous
    signing secrets past their overlap window are
    removed on schedule instead of lingering
    encrypted on dormant datasets until the next
    signing access, logging the count only. Each
    purge is audited once in the store."""
    count = store.purge_expired_signing_overlaps(
        db_path, now=now, retry=retry)
    if count:
        logger.info(
            "event=signing_overlap_purge count=%s",
            count)
    return count


def retry_interrupted_signing_purge(db_path,
                                    now=None):
    """Hourly resume of an interrupted overlap
    purge (track DL). A purge that crashed after
    some batches committed leaves a partial
    record; instead of waiting for the next daily
    run, the scheduler retries it within the
    hour, at most SIGNING_PURGE_MAX_RETRIES times,
    so a purge that crashes every time cannot
    spin forever. Returns the count purged by the
    retry, or 0 when there is nothing to resume
    or the retry bound is used up."""
    status = store.signing_overlap_purge_status(
        db_path, now=now)
    if not status or not status["interrupted"]:
        return 0
    if status["retries_exhausted"]:
        logger.warning(
            "event=signing_overlap_purge_retry_"
            "exhausted retries=%s",
            status["run_retries"])
        return 0
    logger.warning(
        "event=signing_overlap_purge_retry"
        " attempt=%s batches=%s purged=%s",
        status["run_retries"] + 1,
        status["run_batches"], status["run_purged"])
    return purge_expired_signing_overlaps(
        db_path, now=now, retry=True)


def purge_ops_reauth_failures(db_path, now=None):
    """Hourly limiter housekeeping (tracks CA, CC):
    expired re-auth failure rows are deleted and stale
    reservations settled on schedule instead of
    lingering until the next password check, logging
    the count only."""
    count = store.purge_ops_reauth_failures(
        db_path, now=now)
    if count:
        logger.info(
            "event=ops_reauth_purge count=%s", count)
    return count


def purge_previous_secret_sightings(
        db_path, now=None, environ=None):
    """Daily sighting retention (track BR): rows for
    secrets no longer configured are purged after ninety
    days, logging the count only. Configured current and
    previous secrets keep their rows."""
    env = os.environ if environ is None else environ
    configured = [
        env.get("DATAWATCH_SECRET", ""),
        env.get("DATAWATCH_SECRET_PREVIOUS", "")]
    if configured[1]:
        # Stamp last_seen while configured, so retention
        # runs from the last configured day even if no
        # form token was verified that day.
        store.record_previous_secret_sighting(
            db_path, configured[1],
            env.get("DATAWATCH_SECRET_PREVIOUS_KEY_ID", "")
            or store.DEFAULT_PREVIOUS_KEY_ID, now=now)
    count = store.purge_stale_previous_secret_sightings(
        db_path, configured, now=now)
    if count:
        logger.info(
            "event=previous_secret_sighting_purge "
            "count=%s", count)
    return count


def evaluate_previous_secret_alert(
        db_path, now=None, environ=None, *, _slack_text, _deliver_webhook):
    """One combined overdue alert per day to the ops
    webhook (tracks BR, BT). Fires when a previous
    secret passes the seven-day rotation window,
    including when the fourteen-day cutoff has stopped
    it verifying. Alternating previous secrets share
    one daily alert naming every overdue key id, and a
    snoozed secret is left out until its snooze ends.
    Plain wording, key ids and ages only, never secret
    values. No DATAWATCH_OPS_WEBHOOK_URL means no alert
    and no claim, so configuring one later still alerts
    that day. Returns the delivery result or None."""
    env = os.environ if environ is None else environ
    previous = env.get("DATAWATCH_SECRET_PREVIOUS", "")
    url = env.get("DATAWATCH_OPS_WEBHOOK_URL", "")
    if not previous or not url:
        return None
    moment = now or timeutil.utc_now()
    since = store.corrected_previous_secret_since(
        db_path, previous) or env.get(
        "DATAWATCH_SECRET_PREVIOUS_SINCE", "")
    override = env.get(
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE", "") == "1"
    override_until = env.get(
        "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL", "")
    key_id = env.get(
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID", "") or \
        store.DEFAULT_PREVIOUS_KEY_ID
    first_seen = store.record_previous_secret_sighting(
        db_path, previous, key_id, now=moment)
    ages = [
        age for age in (
            store.previous_secret_age_days(
                since, now=moment),
            store.previous_secret_age_days(
                first_seen, now=moment))
        if age is not None]
    if not ages:
        return None
    age = max(ages)
    if age <= store.PREVIOUS_SECRET_WARN_DAYS:
        return None
    current_hash = store._previous_secret_hash(previous)
    candidates = []
    snoozed = []
    current_snooze = store._snoozed_until_for_hash(
        db_path, current_hash, now=moment)
    entry = {
        "secret_hash": current_hash,
        "key_id": key_id, "age_days": age,
        "current": True}
    # A snooze covering the final two days was only
    # allowed because the override was in effect
    # (track BV). If the override has since expired,
    # the snooze no longer silences those last alerts
    # (track BX).
    override_live = store.previous_override_effective(
        override, override_until, now=moment)
    if current_snooze and not (
            age >= store.PREVIOUS_SECRET_REFUSE_DAYS - 1
            and not override_live):
        entry["snoozed_until"] = current_snooze
        snoozed.append(entry)
    else:
        if current_snooze:
            entry["snooze_overridden"] = current_snooze
            store.void_previous_secret_alert_snooze(
                db_path, current_hash)
        candidates.append(entry)
    for other in store.recent_overdue_previous_secrets(
            db_path, now=moment):
        if other["secret_hash"] == current_hash:
            continue
        other = dict(other)
        other["current"] = False
        until = store._snoozed_until_for_hash(
            db_path, other["secret_hash"], now=moment)
        if until:
            other["snoozed_until"] = until
            snoozed.append(other)
        else:
            candidates.append(other)
    if not candidates:
        # Every overdue secret is snoozed; burn no claim,
        # so the alert resumes the day the snooze ends.
        return None
    if not store.claim_combined_previous_secret_alert(
            db_path, moment.date().isoformat()):
        return None
    verifying = store.previous_secret_verification_allowed(
        previous, since, override, override_until,
        first_seen, now=moment)
    # Consequence and deadline in the alert itself
    # (track BR review): the operator should not need
    # the ops page to know whether removal is safe.
    basis = moment.date() - datetime.timedelta(days=age)
    refuse_after = basis + datetime.timedelta(
        days=store.PREVIOUS_SECRET_REFUSE_DAYS)
    if verifying and override:
        state = (
            "It still verifies form tokens only because "
            "the override holds the window open"
            + (f" until {override_until}."
               if override_until else
               " with no expiry recorded."))
        if not override_until and age > \
                store.PREVIOUS_OVERRIDE_ESCALATION_DAYS:
            state += (
                " The override is long-running: set "
                "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL "
                "to a near date or remove it.")
    elif verifying:
        state = (
            "It still verifies form tokens. Startup "
            f"refuses and verification stops after "
            f"{refuse_after.isoformat()} UTC unless the "
            "override is set, so removal before then is "
            "the clean finish.")
    else:
        state = (
            "It has stopped verifying form tokens past "
            "the fourteen-day limit, so removing it now "
            "breaks nothing that still works.")
    def _key_line(c):
        cutoff = moment.date() + datetime.timedelta(
            days=store.PREVIOUS_SECRET_REFUSE_DAYS
            - c["age_days"])
        if c["age_days"] > \
                store.PREVIOUS_SECRET_REFUSE_DAYS:
            return (
                f"{_slack_text(c['key_id'] or 'previous')} "
                f"({c['age_days']} days, verification "
                "ended)")
        return (
            f"{_slack_text(c['key_id'] or 'previous')} "
            f"({c['age_days']} days, verification ends "
            f"after {cutoff.isoformat()} UTC)")

    named = ", ".join(_key_line(c) for c in candidates)
    snooze_note = ""
    if entry.get("snooze_overridden"):
        snooze_note += (
            " The alert snooze (through "
            f"{entry['snooze_overridden']} UTC) no "
            "longer applies: it covered the final "
            "days only while the override was in "
            "effect, and the override expired"
            + (f" after {override_until} UTC."
               if override_until else ".")
            + " Renewing the override does not "
            "restore the snooze; snooze again from "
            "the ops page if still wanted.")
    if snoozed:
        snooze_note += (
            " Also overdue but snoozed, so not alerting: "
            + ", ".join(
                f"{_slack_text(c['key_id'] or 'previous')} "
                f"({c['age_days']} days, alerts resume "
                f"after {c['snoozed_until']} UTC)"
                for c in snoozed) + ".")
    if len(candidates) > 1 or snoozed:
        intro = (
            "DataWatch operator alert: previous secrets "
            f"{named} are past the seven-day rotation "
            f"window. For the configured one: {state}"
            f"{snooze_note} ")
    else:
        intro = (
            f"DataWatch operator alert: the previous "
            f"secret (key id {_slack_text(key_id)}) has "
            f"been configured for {age} days, past the "
            f"seven-day rotation window. {state}"
            f"{snooze_note} ")
    message = (
        intro + "Remove "
        "DATAWATCH_SECRET_PREVIOUS, "
        "DATAWATCH_SECRET_PREVIOUS_KEY_ID, "
        "DATAWATCH_SECRET_PREVIOUS_SINCE, and any "
        "override together, then restart. Details on "
        "the admin ops page at /admin/ops.")
    payload = {
        "text": message,
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "previous_secret.overdue",
        # Deterministic id so a retry after a lost
        # response can be deduplicated by the receiver.
        "event_id": (
            "previous-secret-overdue-"
            + moment.date().isoformat() + "-"
            + "-".join(c["key_id"] or "previous"
                       for c in candidates)),
        "key_id": key_id,
        "key_ids": [c["key_id"] for c in candidates],
        "age_days": age,
        "verifying": verifying,
        "created_at": store._utc_now(),
    }
    result = _deliver_webhook(url, payload)
    if result["ok"]:
        store.mark_combined_previous_secret_alert_sent(
            db_path, moment.date().isoformat())
    logger.warning(
        "event=previous_secret_overdue_alert age_days=%s "
        "verifying=%s ok=%s", age, verifying, result["ok"])
    return result

def start_scheduler(db_path, interval_seconds=60, *, evaluate_freshness, evaluate_acknowledgement_alerts, evaluate_group_rename_transitions, drain_job_queue, run_due_checks):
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
