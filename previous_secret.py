"""Previous-secret alert machinery (track GD, split IM).

Sighting and age machinery lives in
previous_secret_sightings and rotation-date corrections
live in previous_secret_corrections; both are re-exported
here so secret_tokens, store, and other callers are
unchanged. The snooze group lives in
previous_secret_snooze and is likewise re-exported here.
Never imports secret_tokens or store. Patch
previous_secret_sightings for the sighting names,
previous_secret_corrections for the correction names,
previous_secret_snooze for the snooze names, and
previous_secret (this module) for the alert names.
"""

import sqlite3
from datetime import timedelta

import dbconn
import previous_secret_corrections as _corrections_module
import previous_secret_snooze as _snooze_module
import previous_secret_sightings as _sightings_module
import reauth as _reauth_module
import timeutil

_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_connect = dbconn.connect

PREVIOUS_SECRET_WARN_DAYS = \
    _sightings_module.PREVIOUS_SECRET_WARN_DAYS
PREVIOUS_SECRET_REFUSE_DAYS = \
    _sightings_module.PREVIOUS_SECRET_REFUSE_DAYS
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = \
    _sightings_module.PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS
PREVIOUS_OVERRIDE_ESCALATION_DAYS = \
    _sightings_module.PREVIOUS_OVERRIDE_ESCALATION_DAYS
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = \
    _sightings_module.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS
parse_previous_since = _sightings_module.parse_previous_since
previous_secret_age_days = \
    _sightings_module.previous_secret_age_days
previous_override_effective = \
    _sightings_module.previous_override_effective
previous_secret_verification_allowed = \
    _sightings_module.previous_secret_verification_allowed
_previous_secret_hash = \
    _sightings_module._previous_secret_hash
record_previous_secret_sighting = \
    _sightings_module.record_previous_secret_sighting
previous_secret_first_seen = \
    _sightings_module.previous_secret_first_seen
purge_stale_previous_secret_sightings = \
    _sightings_module.purge_stale_previous_secret_sightings
correct_previous_secret_since = \
    _corrections_module.correct_previous_secret_since
corrected_previous_secret_since = \
    _corrections_module.corrected_previous_secret_since
PREVIOUS_SECRET_ALERT_SNOOZE_DAYS = \
    _snooze_module.PREVIOUS_SECRET_ALERT_SNOOZE_DAYS
snooze_previous_secret_alert = \
    _snooze_module.snooze_previous_secret_alert
void_previous_secret_alert_snooze = \
    _snooze_module.void_previous_secret_alert_snooze
previous_secret_alert_snoozed_until = \
    _snooze_module.previous_secret_alert_snoozed_until
_snoozed_until_for_hash = \
    _snooze_module._snoozed_until_for_hash


def claim_previous_secret_alert(
        db_path, previous_secret, alert_date):
    """True when today's overdue alert still needs sending
    for this previous secret (track BR). The claim row is
    pending until mark_previous_secret_alert_sent, so a
    failed delivery or a crash after claiming retries on
    a later tick instead of silencing the day. Only a
    hash is stored."""
    if not previous_secret:
        return False
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "INSERT OR IGNORE INTO previous_secret_alerts "
            "(secret_hash, alert_date, sent) "
            "VALUES (?, ?, 0)", (digest, alert_date))
        row = conn.execute(
            "SELECT sent FROM previous_secret_alerts "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date)).fetchone()
    return bool(row) and not row[0]


def mark_previous_secret_alert_sent(
        db_path, previous_secret, alert_date):
    """Mark today's overdue alert delivered, so later
    ticks the same day stay quiet."""
    if not previous_secret:
        return
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "UPDATE previous_secret_alerts SET sent = 1 "
            "WHERE secret_hash = ? AND alert_date = ?",
            (_previous_secret_hash(previous_secret),
             alert_date))


def recent_overdue_previous_secrets(db_path, now=None,
                                    within_days=3):
    """Sighted previous secrets configured recently and
    past the seven-day window (track BT combined alert):
    alternating previous secrets each used to alert on
    their own day. Returns dicts with hash, key id,
    first_seen, and age from first sighting. Hashes and
    labels only, never values."""
    moment = now or timeutil.utc_now()
    recent = (moment.date() - timedelta(
        days=within_days)).isoformat()
    out = []
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            rows = conn.execute(
                "SELECT secret_hash, key_id, first_seen, "
                "last_seen FROM "
                "previous_secret_sightings "
                "WHERE COALESCE(NULLIF(last_seen, ''), "
                "first_seen) >= ?", (recent,)).fetchall()
    except sqlite3.Error:
        return out
    for digest, key_id, first_seen, last_seen in rows:
        age = previous_secret_age_days(
            first_seen, now=moment)
        if age is not None and \
                age > PREVIOUS_SECRET_WARN_DAYS:
            out.append({
                "secret_hash": digest,
                "key_id": key_id or "",
                "first_seen": first_seen,
                "age_days": age,
            })
    return out


def claim_combined_previous_secret_alert(db_path,
                                         alert_date):
    """True when today's combined overdue alert still
    needs sending (track BT): one claim per day across
    all previous secrets, pending until marked sent, so
    alternating secrets share one daily alert."""
    digest = _previous_secret_hash(
        "combined-previous-secret-alert")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "INSERT OR IGNORE INTO previous_secret_alerts "
            "(secret_hash, alert_date, sent) "
            "VALUES (?, ?, 0)", (digest, alert_date))
        row = conn.execute(
            "SELECT sent FROM previous_secret_alerts "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date)).fetchone()
    return bool(row) and not row[0]


def mark_combined_previous_secret_alert_sent(
        db_path, alert_date):
    digest = _previous_secret_hash(
        "combined-previous-secret-alert")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "UPDATE previous_secret_alerts SET sent = 1 "
            "WHERE secret_hash = ? AND alert_date = ?",
            (digest, alert_date))
