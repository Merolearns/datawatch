"""Previous-secret alert machinery (track GD, split IM).

Sighting and age machinery lives in
previous_secret_sightings and is re-exported here so
secret_tokens, store, and other callers are unchanged.
Never imports secret_tokens or store. Patch
previous_secret_sightings for the sighting names and
previous_secret (this module) for the alert names.
"""

import sqlite3
from datetime import timedelta

import audit as _audit_module
import dbconn
import previous_secret_sightings as _sightings_module
import reauth as _reauth_module
import timeutil

_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table
_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso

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


def correct_previous_secret_since(
        db_path, previous_secret, previous_key_id=None,
        corrected_since="", reason="",
        actor_user_id=None, now=None):
    """Record a corrected rotation date (track BT), for
    an erroneously old DATAWATCH_SECRET_PREVIOUS_SINCE.
    Returns (True, "") or (False, plain error). The
    earliest-credible rule still binds: the corrected
    date may not be later than the first sighting, so a
    correction can repair a date recorded too old but
    can never extend the window past fourteen days from
    first sighting. A reason is required and audited;
    the secret value is never stored."""
    if not previous_secret:
        return False, "No previous secret is configured."
    corrected = (corrected_since or "").strip()
    parsed = parse_previous_since(corrected)
    if parsed is None:
        return False, (
            "The corrected date is not a YYYY-MM-DD date.")
    moment = now or timeutil.utc_now()
    if (moment.date() - parsed.date()).days < -1:
        return False, (
            "The corrected date is in the future, so the "
            "previous secret age cannot be judged from it.")
    reason = " ".join((reason or "").split())[:200]
    if not reason:
        return False, (
            "A short reason is required, so the correction "
            "can be audited later.")
    first_seen = record_previous_secret_sighting(
        db_path, previous_secret, previous_key_id, now=now)
    if first_seen and corrected > first_seen:
        return False, (
            "The corrected date is later than the first "
            f"sighting ({first_seen}), the first day this "
            "deployment saw this secret configured. The "
            "earliest "
            "credible date wins, so a correction cannot "
            "extend the window past fourteen days from "
            "first sighting; nothing was saved.")
    with _connect(db_path) as conn:
        _ensure_sighting_tables(conn)
        _ensure_audit_table(conn)
        conn.execute(
            "INSERT INTO "
            "previous_secret_since_corrections "
            "(secret_hash, key_id, corrected_since, "
            "reason, actor_user_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(secret_hash) DO UPDATE SET "
            "key_id = excluded.key_id, "
            "corrected_since = excluded.corrected_since, "
            "reason = excluded.reason, "
            "actor_user_id = excluded.actor_user_id, "
            "created_at = excluded.created_at",
            (_previous_secret_hash(previous_secret),
             previous_key_id or "", corrected, reason,
             actor_user_id, _utc_now()))
        _audit(
            conn, "previous_secret_since_corrected",
            "Previous-secret rotation date corrected",
            actor_user_id=actor_user_id,
            reason_given=True,
            corrected_since=corrected,
            first_seen=first_seen)
    return True, ""


def corrected_previous_secret_since(db_path,
                                    previous_secret):
    """Admin-corrected rotation date for this secret, or
    "". When present it replaces the environment date
    for age, alert, and live-cutoff judging; the first
    sighting still caps the window."""
    if not previous_secret:
        return ""
    try:
        with _connect(db_path) as conn:
            _ensure_sighting_tables(conn)
            row = conn.execute(
                "SELECT corrected_since FROM "
                "previous_secret_since_corrections "
                "WHERE secret_hash = ?",
                (_previous_secret_hash(previous_secret),)
            ).fetchone()
    except sqlite3.Error:
        return ""
    return row[0] if row else ""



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
