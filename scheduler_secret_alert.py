"""Previous-secret overdue operator alert.

Extracted from scheduler.py (track IX). The scheduler loop and
monitor wrapper keep resolving the same object through the
re-export in scheduler; patch
scheduler_secret_alert.evaluate_previous_secret_alert for the
implementation. The Slack text and webhook delivery functions
stay injected parameters, exactly as before the split.
"""

import datetime
import logging
import os

import store
import timeutil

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
