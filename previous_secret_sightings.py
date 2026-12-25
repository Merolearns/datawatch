"""Previous-secret sighting and age machinery (track IM).

Extracted verbatim from previous_secret; previous_secret
re-exports every name here so secret_tokens, store, and
other callers are unchanged. Leaf module: imports dbconn,
timeutil, reauth (sighting schema), and the standard
library only; never imports previous_secret, secret_tokens,
or store. Patch previous_secret_sightings (this module)
for the moved names, not previous_secret.

Track SP: the verification-window names (rotation-date
parsing, age, override, and the live allowed check, plus
the warn, refuse, and sighting-grace day constants) live
in previous_secret_window and are re-exported below by
binding; patch previous_secret_window for those bodies.
"""

import hashlib
import sqlite3
from datetime import timedelta

import dbconn
import previous_secret_window as _window_module
import reauth as _reauth_module
import timeutil

_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_connect = dbconn.connect

PREVIOUS_SECRET_WARN_DAYS = _window_module.PREVIOUS_SECRET_WARN_DAYS
PREVIOUS_SECRET_REFUSE_DAYS = \
    _window_module.PREVIOUS_SECRET_REFUSE_DAYS
parse_previous_since = _window_module.parse_previous_since
previous_secret_age_days = _window_module.previous_secret_age_days
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = \
    _window_module.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS
previous_override_effective = \
    _window_module.previous_override_effective
previous_secret_verification_allowed = \
    _window_module.previous_secret_verification_allowed


# Track BR: first-sighting rows for secrets no longer
# configured are purged after this many days, so the table
# does not keep a hash of every secret ever rotated. An
# override with no expiry escalates on the ops page once
# the previous secret has been around this long.
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = 90
PREVIOUS_OVERRIDE_ESCALATION_DAYS = 30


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
