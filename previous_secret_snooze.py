"""Previous-secret alert snooze machinery (track OS).

The snooze group moved verbatim out of previous_secret:
the snooze day choices, the snooze writer, the snooze
void, and the snoozed-until readers. previous_secret
re-exports every name here so secret_tokens, store, and
other callers are unchanged. Never imports
previous_secret, secret_tokens, or store. Patch
previous_secret_snooze for the snooze names. Only
hashes, day counts, and dates are stored or audited,
never secret values.
"""

import sqlite3
from datetime import timedelta

import audit as _audit_module
import dbconn
import previous_secret_corrections as _corrections_module
import previous_secret_sightings as _sightings_module
import reauth as _reauth_module
import timeutil

_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table
_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso

PREVIOUS_SECRET_REFUSE_DAYS = \
    _sightings_module.PREVIOUS_SECRET_REFUSE_DAYS
parse_previous_since = _sightings_module.parse_previous_since
previous_override_effective = \
    _sightings_module.previous_override_effective
_previous_secret_hash = \
    _sightings_module._previous_secret_hash
record_previous_secret_sighting = \
    _sightings_module.record_previous_secret_sighting
corrected_previous_secret_since = \
    _corrections_module.corrected_previous_secret_since


PREVIOUS_SECRET_ALERT_SNOOZE_DAYS = (1, 3, 7)


def snooze_previous_secret_alert(
        db_path, previous_secret, previous_key_id=None,
        days=1, actor_user_id=None, now=None,
        since_text="", override=False, override_until=""):
    """Snooze the daily overdue alert for this previous
    secret (track BT). Returns the last snoozed date
    (YYYY-MM-DD), or "" for an invalid request. The
    fourteen-day cutoff is unaffected: snoozing silences
    the reminder, never the retirement. A snooze may not
    cover the final two days before the cutoff unless
    the override is in effect (track BV): those are the
    last alerts that can still prompt removal in time.
    Audited with the day count only, never the secret
    value."""
    if not previous_secret or days not in \
            PREVIOUS_SECRET_ALERT_SNOOZE_DAYS:
        return ""
    moment = now or timeutil.utc_now()
    until = (moment.date() + timedelta(days=days - 1)
             ).isoformat()
    if not previous_override_effective(
            override, override_until, now=moment):
        corrected = corrected_previous_secret_since(
            db_path, previous_secret)
        basis_text = corrected or (since_text or "").strip()
        first_seen = record_previous_secret_sighting(
            db_path, previous_secret, previous_key_id,
            now=moment)
        candidates = [
            parse_previous_since(text).date()
            for text in (basis_text, first_seen)
            if parse_previous_since(text) is not None]
        if candidates:
            basis = min(candidates)
            final_start = basis + timedelta(
                days=PREVIOUS_SECRET_REFUSE_DAYS - 1)
            final_end = basis + timedelta(
                days=PREVIOUS_SECRET_REFUSE_DAYS)
            if moment.date() <= final_end and \
                    until >= final_start.isoformat():
                return ""
    digest = _previous_secret_hash(previous_secret)
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        _ensure_audit_table(conn)
        columns = [row[1] for row in conn.execute(
            "PRAGMA table_info("
            "previous_secret_alert_snoozes)")]
        if "total_days" not in columns:
            conn.execute(
                "ALTER TABLE "
                "previous_secret_alert_snoozes "
                "ADD COLUMN total_days INTEGER "
                "NOT NULL DEFAULT 0")
        row = conn.execute(
            "SELECT total_days FROM "
            "previous_secret_alert_snoozes "
            "WHERE secret_hash = ?", (digest,)).fetchone()
        total = (row[0] if row else 0) + days
        # Cumulative cap (track BT review): renewable
        # snoozes must not silence the alert for the
        # whole window. Seven days total per secret,
        # then the daily alert resumes for good.
        if total > max(PREVIOUS_SECRET_ALERT_SNOOZE_DAYS):
            return ""
        conn.execute(
            "INSERT INTO previous_secret_alert_snoozes "
            "(secret_hash, key_id, snoozed_until, "
            "created_at, total_days) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "key_id = excluded.key_id, "
            "snoozed_until = excluded.snoozed_until, "
            "created_at = excluded.created_at, "
            "total_days = excluded.total_days",
            (digest, previous_key_id or "", until,
             _utc_now(), total))
        _audit(
            conn, "previous_secret_alert_snoozed",
            "Overdue previous-secret alert snoozed",
            actor_user_id=actor_user_id, days=days,
            total_days=total, snoozed_until=until)
    return until


def void_previous_secret_alert_snooze(db_path, digest):
    """Delete a snooze row by secret hash (track BX
    review): a snooze ignored because the override
    expired must not silently reactivate if the
    override is renewed later."""
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        conn.execute(
            "DELETE FROM previous_secret_alert_snoozes "
            "WHERE secret_hash = ?", (digest,))


def previous_secret_alert_snoozed_until(
        db_path, previous_secret, now=None):
    """Last snoozed date when the overdue alert is
    currently snoozed for this secret, else "". A snooze
    covering today suppresses today's alert; the alert
    resumes the day after snoozed_until."""
    if not previous_secret:
        return ""
    return _snoozed_until_for_hash(
        db_path, _previous_secret_hash(previous_secret),
        now=now)


def _snoozed_until_for_hash(db_path, digest, now=None):
    moment = now or timeutil.utc_now()
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            row = conn.execute(
                "SELECT snoozed_until FROM "
                "previous_secret_alert_snoozes "
                "WHERE secret_hash = ?",
                (digest,)).fetchone()
    except sqlite3.Error:
        return ""
    if not row:
        return ""
    return row[0] if row[0] >= \
        moment.date().isoformat() else ""
