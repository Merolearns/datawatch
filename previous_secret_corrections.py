"""Previous-secret rotation-date corrections (track KQ).

Extracted verbatim from previous_secret, which re-exports
both names so callers are unchanged. Never imports
previous_secret or store. Patch this module for the
correction names and their leaf-internal dependencies.
"""

import sqlite3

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
parse_previous_since = _sightings_module.parse_previous_since
record_previous_secret_sighting = \
    _sightings_module.record_previous_secret_sighting
_previous_secret_hash = \
    _sightings_module._previous_secret_hash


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

