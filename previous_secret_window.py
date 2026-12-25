"""Previous-secret verification window (track SP).

Extracted verbatim from previous_secret_sightings: the
rotation-date parsing, age, override, and live
verification-window logic, plus the warn, refuse, and
sighting-grace day constants. previous_secret_sightings
re-exports every name here by binding, so previous_secret,
secret_tokens, store, and other callers are unchanged.
Leaf module: imports timeutil and the standard library
only; never imports previous_secret_sightings,
previous_secret, secret_tokens, or store. Patch
previous_secret_window (this module) for the moved names;
the re-export bindings on previous_secret_sightings do
not reach callers who resolved the leaf binding, and
patching the leaf does not rebind the resident module
attribute.
"""

from datetime import datetime, timezone

import timeutil


PREVIOUS_SECRET_WARN_DAYS = 7
PREVIOUS_SECRET_REFUSE_DAYS = 14


def parse_previous_since(text):
    """Date the previous secret was configured, as an aware
    UTC datetime at midnight, or None when unset or not a
    plain YYYY-MM-DD date. Blank means unset, matching the
    key id convention for deploy templates."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def previous_secret_age_days(since_text, now=None):
    """Whole days since the previous secret was configured,
    or None when no valid date is recorded. Negative when
    the recorded date is in the future."""
    since = parse_previous_since(since_text)
    if since is None:
        return None
    now = now or timeutil.utc_now()
    return (now.date() - since.date()).days


# Track BP: when no rotation date is recorded, the first
# sighting of the previous secret is stored and gives the
# operator this many days to record the date before the
# ops page treats the previous secret as overdue. The
# fourteen-day live cutoff below also runs from that first
# sighting, so omitting the date cannot keep an old secret
# verifying forever.
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = 7


def previous_override_effective(override, override_until="",
                                now=None):
    """True when the retirement override currently applies.
    An override may carry an expiry date (track BP): past
    that date the refusal and the live cutoff return, so a
    forgotten override cannot hold the window open forever.
    An unparseable expiry date is not effective; startup
    refuses on it in previous_secret_guard."""
    if not override:
        return False
    text = (override_until or "").strip()
    if not text:
        return True
    until = parse_previous_since(text)
    if until is None:
        return False
    moment = now or timeutil.utc_now()
    return moment.date() <= until.date()


def previous_secret_verification_allowed(
        previous_secret, since_text="", override=False,
        override_until="", first_seen_text="", now=None):
    """True when the previous secret may still verify tokens
    and fingerprints right now (track BP live check). The
    startup guard only runs at boot, so a long-running
    process would otherwise keep an old secret verifying
    past the fourteen-day limit until the next restart.
    Age runs from the recorded rotation date, or from the
    stored first sighting when no date was recorded. With
    no basis date at all the secret still verifies; the
    sighting is recorded on first use and starts the clock.
    The current secret is never affected."""
    if not previous_secret:
        return False
    ages = [
        age for age in (
            previous_secret_age_days(since_text, now=now),
            previous_secret_age_days(
                first_seen_text, now=now))
        if age is not None]
    if not ages:
        return True
    # Earliest credible date wins: recording a rotation
    # date after the first sighting cannot extend the
    # window past fourteen days from that sighting.
    age = max(ages)
    if age <= PREVIOUS_SECRET_REFUSE_DAYS:
        return True
    return previous_override_effective(
        override, override_until, now=now)
