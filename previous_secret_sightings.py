"""Previous-secret sighting and age machinery (track IM).

Extracted verbatim from previous_secret.py; previous_secret
re-exports every name here so secret_tokens, store, and
other callers are unchanged. Leaf module: imports dbconn,
timeutil, reauth (sighting schema), and the standard
library only; never imports previous_secret, secret_tokens,
or store. Patch previous_secret_sightings (this module)
for the moved names, not previous_secret.
"""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import dbconn
import reauth as _reauth_module
import timeutil

_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_connect = dbconn.connect


PREVIOUS_SECRET_WARN_DAYS = 7
PREVIOUS_SECRET_REFUSE_DAYS = 14

# Track BR: first-sighting rows for secrets no longer
# configured are purged after this many days, so the table
# does not keep a hash of every secret ever rotated. An
# override with no expiry escalates on the ops page once
# the previous secret has been around this long.
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = 90
PREVIOUS_OVERRIDE_ESCALATION_DAYS = 30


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


def _previous_secret_hash(previous_secret):
    return hashlib.sha256(
        str(previous_secret).encode(
            "utf-8", "surrogatepass")).hexdigest()



def record_previous_secret_sighting(
        db_path, previous_secret, previous_key_id=None,
        now=None):
    """First-seen date (YYYY-MM-DD) for this previous
    secret, recording today on first sighting. Only a hash
    of the secret is stored, keyed with its label, so a
    different previous secret in a later rotation starts a
    fresh clock. Returns "" when no previous secret."""
    if not previous_secret:
        return ""
    moment = now or timeutil.utc_now()
    today = moment.date().isoformat()
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # First sighting never moves; last_seen tracks the
        # latest day this secret was configured, so the
        # retention purge runs from last configuration,
        # not first sighting (track BR review: purging on
        # first-sighting age would reset the clock of a
        # secret restored after a rollback).
        conn.execute(
            "INSERT INTO previous_secret_sightings "
            "(secret_hash, key_id, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "last_seen = excluded.last_seen",
            (digest, previous_key_id or "", today, today))
        row = conn.execute(
            "SELECT first_seen FROM "
            "previous_secret_sightings "
            "WHERE secret_hash = ?", (digest,)).fetchone()
    return row[0] if row else today


def previous_secret_first_seen(db_path, previous_secret):
    """Stored first-seen date for this previous secret, or
    "" when never sighted. Read-only; recording happens in
    record_previous_secret_sighting."""
    if not previous_secret:
        return ""
    try:
        with _connect(db_path) as conn:
            row = conn.execute(
                "SELECT first_seen FROM "
                "previous_secret_sightings "
                "WHERE secret_hash = ?",
                (_previous_secret_hash(previous_secret),)
            ).fetchone()
    except sqlite3.Error:
        return ""
    return row[0] if row else ""


def purge_stale_previous_secret_sightings(
        db_path, configured_secrets=(), now=None):
    """Delete first-sighting rows older than the retention
    window whose secret is no longer configured (track
    BR). Configured secrets keep their row however old, so
    the missing-date clock never resets under a live
    previous secret. Old overdue-alert claims go too.
    Returns the number of rows deleted."""
    moment = now or timeutil.utc_now()
    cutoff = (moment.date() - timedelta(
        days=PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS)
    ).isoformat()
    keep = [_previous_secret_hash(secret)
            for secret in configured_secrets if secret]
    deleted = 0
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        # Retention runs from last_seen, the latest day
        # the secret was configured, falling back to
        # first_seen for rows from before last_seen
        # existed. A secret configured yesterday keeps
        # its clock however old the first sighting is.
        seen = ("COALESCE(NULLIF(last_seen, ''), "
                "first_seen)")
        if keep:
            marks = ", ".join("?" for _ in keep)
            cursor = conn.execute(
                "DELETE FROM previous_secret_sightings "
                f"WHERE {seen} < ? AND secret_hash "
                f"NOT IN ({marks})", [cutoff] + keep)
        else:
            cursor = conn.execute(
                "DELETE FROM previous_secret_sightings "
                f"WHERE {seen} < ?", (cutoff,))
        deleted += cursor.rowcount
        cursor = conn.execute(
            "DELETE FROM previous_secret_alerts "
            "WHERE alert_date < ?", (cutoff,))
        deleted += cursor.rowcount
    return deleted
