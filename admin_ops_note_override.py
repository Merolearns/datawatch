"""Admin ops note previous-secret override lines (track SW).

Extracted from admin_ops_note_previous:
_previous_override_lines builds the override lines for the
operator note (whether the previous-secret override is on,
expired, or off, and the long-running escalation line when an
override with no expiry, or one far out, has been in place
past the escalation age, track BR). Counts, ages, and dates
only, never secret values. admin_ops_note_previous re-exports
it and calls it from _previous_secret_lines, so the rendered
note is unchanged. admin_ops_note_override is canonical for
the override lines: patch _previous_override_lines here, not
through admin_ops_note_previous. Like the caller, it reads
the store helpers through the store module, so patches on
store govern both. The caller passes the config values in
by keyword; the store helpers behind this path take explicit
arguments and never read or write the Flask config (verified
by grep over their modules), so reading the values at the
call site cannot observe a mid-call config change in either
version. The moved block was previously inline statements,
not a function, so no pickle of it by an older path exists;
pickles by the new leaf path would not unpickle on a build
from before this move, and no persisted function pickles are
known in the app.
"""

import store
import timeutil


def _previous_override_lines(db_path, secret, key_id, age,
                             override, override_until):
    lines = []
    override_on = \
        store.previous_override_effective(
            override,
            override_until)
    lines.append(
        "Previous secret override: "
        + ("ON, active exception, remove with "
           "the previous secret"
           + (f"; expires {override_until}"
              if override_until else
              "; no expiry recorded, set "
              "DATAWATCH_SECRET_PREVIOUS_"
              "OVERRIDE_UNTIL")
           if override_on
           else "EXPIRED on " + override_until
           + ", refusal and live cutoff apply"
           if override
           and override_until
           else "off"))
    expiry_date = store.parse_previous_since(
        override_until)
    far_expiry = expiry_date is not None and (
        expiry_date.date()
        - timeutil.utc_now().date()).days \
        > store.PREVIOUS_OVERRIDE_ESCALATION_DAYS
    if override_on and (not override_until
                        or far_expiry):
        # Override with no expiry, or one so far
        # out it may as well be none (track BR):
        # past thirty days from the earliest basis
        # date the wording escalates, since nothing
        # else will end this exception soon.
        first_seen = \
            store.record_previous_secret_sighting(
                db_path,
                secret,
                key_id)
        basis_ages = [
            basis for basis in (
                age,
                store.previous_secret_age_days(
                    first_seen))
            if basis is not None]
        if basis_ages and max(basis_ages) > \
                store.PREVIOUS_OVERRIDE_ESCALATION_DAYS:
            lines.append(
                "Status: OVERRIDE LONG-RUNNING, "
                "the previous secret has been "
                f"configured {max(basis_ages)} days "
                "with an override that has "
                + ("no expiry"
                   if not override_until else
                   f"an expiry far out "
                   f"({override_until})")
                + ", so nothing will end this "
                "exception soon on its own. Remove "
                "the "
                "previous secret and the override, "
                "or set "
                "DATAWATCH_SECRET_PREVIOUS_"
                "OVERRIDE_UNTIL to a near date.")
    return lines
