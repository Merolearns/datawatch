"""Admin ops note previous-secret section (track OJ).

Extracted from admin_ops_note_sections: _previous_secret_lines
builds the previous-secret lines for the operator note (the
previous key id, its recorded age, the sighting grace clock
when no rotation date is recorded, the remove-by and refusal
dates, the override state, and the alert snooze state). Counts,
ages, and dates only, never secret values.
admin_ops_note_sections re-exports it, so the rendered note
is unchanged. admin_ops_note_previous is canonical: patch
_previous_secret_lines here, not through
admin_ops_note_sections. The sighting grace lines (no
rotation date recorded) moved to admin_ops_note_sighting
(track RW) and are re-exported here; patch
_previous_sighting_lines there. The override lines moved to
admin_ops_note_override (track SW) and are re-exported here;
patch _previous_override_lines there.
"""

import datetime

from flask import current_app

import store

from admin_ops_note_override import (  # noqa: F401  (re-exported; patch admin_ops_note_override)
    _previous_override_lines,
)
from admin_ops_note_sighting import (  # noqa: F401  (re-exported; patch admin_ops_note_sighting)
    _previous_sighting_lines,
)


def _previous_secret_lines():
    lines = []
    if current_app.config.get("SECRET_KEY_PREVIOUS"):
        env_since = current_app.config.get(
            "SECRET_KEY_PREVIOUS_SINCE", "")
        corrected_since = \
            store.corrected_previous_secret_since(
                current_app.config["DB_PATH"],
                current_app.config["SECRET_KEY_PREVIOUS"])
        since = corrected_since or env_since
        age = store.previous_secret_age_days(since)
        lines.append(
            "Previous key id: "
            + current_app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID))
        lines.append(
            "Previous secret since: "
            + (since or "not recorded")
            + (f" (corrected from {env_since}; fix "
               "DATAWATCH_SECRET_PREVIOUS_SINCE to "
               "match)" if corrected_since else ""))
        lines.append(
            "Previous secret age: "
            + (f"{age} days" if age is not None
               else "unknown (record the rotation "
               "date)"))
        if age is None:
            # No recorded date (track BP): the stored
            # first sighting starts a grace clock, and
            # past it the previous secret is overdue
            # here and stops verifying at fourteen
            # days from that sighting. The sighting
            # lines live in admin_ops_note_sighting
            # (track RW).
            lines.extend(_previous_sighting_lines(
                current_app.config["DB_PATH"],
                current_app.config["SECRET_KEY_PREVIOUS"],
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_ID",
                    store.DEFAULT_PREVIOUS_KEY_ID)))
        since_date = store.parse_previous_since(since)
        if since_date is not None:
            remove_by = since_date.date() + \
                datetime.timedelta(
                    days=store
                    .PREVIOUS_SECRET_WARN_DAYS)
            refuse_after = since_date.date() + \
                datetime.timedelta(
                    days=store
                    .PREVIOUS_SECRET_REFUSE_DAYS)
            lines.append(
                "Remove previous secret by: "
                + remove_by.isoformat())
            lines.append(
                "Startup refuses after: "
                + refuse_after.isoformat()
                + " without the override")
            if age is not None:
                lines.append(
                    "Status: "
                    + ("overdue" if age > store
                       .PREVIOUS_SECRET_WARN_DAYS
                       else "in window"))
        lines.append(
            "Current and previous values differ: yes")
        override_until = current_app.config.get(
            "SECRET_KEY_PREVIOUS_OVERRIDE_UNTIL", "")
        # The override status line and the
        # long-running escalation line live in
        # admin_ops_note_override (track SW).
        lines.extend(_previous_override_lines(
            db_path=current_app.config["DB_PATH"],
            secret=current_app.config[
                "SECRET_KEY_PREVIOUS"],
            key_id=current_app.config.get(
                "SECRET_KEY_PREVIOUS_ID",
                store.DEFAULT_PREVIOUS_KEY_ID),
            age=age,
            override=current_app.config.get(
                "SECRET_KEY_PREVIOUS_OVERRIDE"),
            override_until=override_until))
        lines.append(
            "Previous secret verifying now: "
            + ("yes" if store
               .previous_secret_for_verification(
                   current_app.config["DB_PATH"],
                   current_app.config["SECRET_KEY_PREVIOUS"],
                   since,
                   override=current_app.config.get(
                       "SECRET_KEY_PREVIOUS_OVERRIDE",
                       False),
                   override_until=override_until,
                   previous_key_id=current_app.config.get(
                       "SECRET_KEY_PREVIOUS_ID",
                       store.DEFAULT_PREVIOUS_KEY_ID))
               else "no, past the fourteen-day "
               "limit in this running process"))
        lines.append(
            "Overdue alerts: "
            + ("configured, one a day to "
               "DATAWATCH_OPS_WEBHOOK_URL once the "
               "previous secret passes seven days"
               if current_app.config.get("OPS_WEBHOOK_URL")
               else "not configured; set "
               "DATAWATCH_OPS_WEBHOOK_URL to get one "
               "plain alert a day once the previous "
               "secret passes seven days"))
        snoozed_until = store\
            .previous_secret_alert_snoozed_until(
                current_app.config["DB_PATH"],
                current_app.config["SECRET_KEY_PREVIOUS"])
        lines.append(
            "Overdue alert snooze: "
            + (f"snoozed through {snoozed_until} UTC; "
               "the alert resumes the next day. The "
               "fourteen-day cutoff is unaffected."
               if snoozed_until else "not snoozed"))
        lines.append(
            "Cleanup removes DATAWATCH_SECRET_"
            "PREVIOUS, DATAWATCH_SECRET_PREVIOUS_"
            "KEY_ID, DATAWATCH_SECRET_PREVIOUS_"
            "SINCE, and any override together, "
            "then restart.")
    else:
        lines.append(
            "Previous secret: not configured "
            "(no rotation window open)")
        if current_app.config.get(
                "SECRET_KEY_PREVIOUS_SINCE") or \
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE") or \
                current_app.config.get(
                    "SECRET_KEY_PREVIOUS_OVERRIDE_"
                    "UNTIL"):
            lines.append(
                "Leftover previous-secret date or "
                "override is set without a previous "
                "secret. Remove it so the next "
                "rotation does not inherit it.")
    return lines
