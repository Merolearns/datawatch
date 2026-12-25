"""Previous-secret overdue operator alert.

Extracted from scheduler.py (track IX). The scheduler loop and
monitor wrapper keep resolving the same object through the
re-export in scheduler; patch
scheduler_secret_alert.evaluate_previous_secret_alert for the
implementation. The Slack text and webhook delivery functions
stay injected parameters, exactly as before the split.
The message and payload assembly lives in
scheduler_secret_alert_message.build_overdue_payload
(track SI), re-exported here by import binding; patch
scheduler_secret_alert_message for the message body.
"""

import logging
import os

import store
import timeutil
from scheduler_secret_alert_message import (  # noqa: F401
    build_overdue_payload,
)

logger = logging.getLogger("monitor")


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
    payload = build_overdue_payload(
        moment, key_id, age, verifying, override,
        override_until, entry, candidates, snoozed,
        _slack_text)
    result = _deliver_webhook(url, payload)
    if result["ok"]:
        store.mark_combined_previous_secret_alert_sent(
            db_path, moment.date().isoformat())
    logger.warning(
        "event=previous_secret_overdue_alert age_days=%s "
        "verifying=%s ok=%s", age, verifying, result["ok"])
    return result
