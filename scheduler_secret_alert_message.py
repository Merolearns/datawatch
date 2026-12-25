"""Overdue previous-secret alert message assembly.

Extracted from scheduler_secret_alert.py (track SI).
The resident evaluator keeps the environment reads,
the sighting and age computation, the snooze split,
the daily claim, and the delivery; this leaf turns
the decided inputs into the exact payload dict that
is delivered, wording unchanged. Patch
scheduler_secret_alert_message.build_overdue_payload
for the message body; the resident resolves its own
imported binding, so patching the leaf attribute does
not reach the evaluator (pinned both directions in
the track SI pin file).
"""

import datetime

import store


def build_overdue_payload(
        moment, key_id, age, verifying, override,
        override_until, entry, candidates, snoozed,
        _slack_text):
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
    return payload
