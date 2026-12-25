"""Admin ops note previous-secret sighting lines (track RW).

Extracted from admin_ops_note_previous:
_previous_sighting_lines builds the sighting grace lines for
the operator note, used when no rotation date is recorded for
the previous secret (track BP): the stored first sighting
starts a grace clock, and past it the previous secret is
overdue here and stops verifying at fourteen days from that
sighting. Counts, ages, and dates only, never secret values.
admin_ops_note_previous re-exports it and calls it from
_previous_secret_lines, so the rendered note is unchanged.
admin_ops_note_sighting is canonical for the sighting lines:
patch _previous_sighting_lines here, not through
admin_ops_note_previous. Like the caller, it reads the store
helpers through the store module, so patches on store govern
both.
"""

import datetime

import store


def _previous_sighting_lines(db_path, secret, key_id):
    lines = []
    first_seen = \
        store.record_previous_secret_sighting(
            db_path,
            secret,
            key_id)
    seen_age = \
        store.previous_secret_age_days(
            first_seen)
    lines.append(
        "Rotation date unknown; previous "
        "secret first observed: "
        + first_seen
        + f" ({seen_age} days ago). This is "
        "not the rotation date.")
    seen_date = store.parse_previous_since(
        first_seen)
    if seen_date is not None:
        lines.append(
            "Verification stops and startup "
            "refuses after: "
            + (seen_date.date()
               + datetime.timedelta(
                   days=store
                   .PREVIOUS_SECRET_REFUSE_DAYS)
               ).isoformat()
            + " UTC unless the rotation date "
            "is recorded or the override is "
            "set. Forms opened before rotation "
            "then need a reload; remove the "
            "previous secret from the "
            "environment to finish.")
    if seen_age is not None and seen_age > \
            store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS:
        lines.append(
            "Status: OVERDUE, no rotation "
            "date recorded past the "
            f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
            "-day grace. Record "
            "DATAWATCH_SECRET_PREVIOUS_SINCE "
            "or remove the previous secret; "
            "it stops verifying fourteen "
            "days after first sighting.")
    else:
        lines.append(
            "Status: in grace, record "
            "DATAWATCH_SECRET_PREVIOUS_SINCE "
            "within "
            f"{store.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS}"
            " days of first sighting.")
    return lines
