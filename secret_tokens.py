"""Secret rotation machinery (tracks FC and FZ).

Extracted verbatim from store.py; store re-exports every name
here so existing callers are unchanged. Leaf module: imports
dbconn, timeutil, audit, reauth (sighting schema), and the
standard library only. create_dataset_once stays in store.py
because it inserts datasets; it calls the claim helpers here
through the store re-exports. The logger keeps the historical
"store" name so log filters and tests are unchanged.
"""

import hashlib
import hmac
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import audit as _audit_module
import dbconn
import reauth as _reauth_module
import timeutil

log = logging.getLogger("store")
_audit = _audit_module._audit
_ensure_audit_table = _audit_module._ensure_audit_table
_ensure_sighting_tables = _reauth_module._ensure_sighting_tables
_add_column_if_missing = dbconn.add_column_if_missing
_connect = dbconn.connect
_utc_now = timeutil.utc_now_iso


# Track FZ: create-token machinery lives in create_tokens;
# re-exported here so store and other callers are unchanged.
import create_tokens as _create_tokens_module
CREATE_TOKEN_MAX_AGE = _create_tokens_module.CREATE_TOKEN_MAX_AGE
INVALID_CREATE_TOKEN_LIMIT = _create_tokens_module.INVALID_CREATE_TOKEN_LIMIT
INVALID_CREATE_TOKEN_WINDOW = _create_tokens_module.INVALID_CREATE_TOKEN_WINDOW
DEFAULT_KEY_ID = _create_tokens_module.DEFAULT_KEY_ID
DEFAULT_PREVIOUS_KEY_ID = _create_tokens_module.DEFAULT_PREVIOUS_KEY_ID
LEGACY_FINGERPRINT_SUNSET = _create_tokens_module.LEGACY_FINGERPRINT_SUNSET
LEGACY_TOKEN_SUNSET = _create_tokens_module.LEGACY_TOKEN_SUNSET
valid_key_id_format = _create_tokens_module.valid_key_id_format
_valid_key_id = _create_tokens_module._valid_key_id
_secret_ring = _create_tokens_module._secret_ring
legacy_token_accepted = _create_tokens_module.legacy_token_accepted
legacy_fingerprint_accepted = _create_tokens_module.legacy_fingerprint_accepted
_create_token_sig = _create_tokens_module._create_token_sig
issue_create_token = _create_tokens_module.issue_create_token
valid_create_token = _create_tokens_module.valid_create_token
create_token_claimed = _create_tokens_module.create_token_claimed
record_invalid_create_token = _create_tokens_module.record_invalid_create_token
_canonical_payload = _create_tokens_module._canonical_payload
_create_fingerprint = _create_tokens_module._create_fingerprint
_keyed_create_fingerprint = _create_tokens_module._keyed_create_fingerprint
_create_fingerprint_candidates = _create_tokens_module._create_fingerprint_candidates
_claim_create_token = _create_tokens_module._claim_create_token
_record_create_token = _create_tokens_module._record_create_token
_token_key = _create_tokens_module._token_key
add_pending_contract = _create_tokens_module.add_pending_contract
take_pending_contract = _create_tokens_module.take_pending_contract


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


# One plain log line per day when the live cutoff stops the
# previous secret verifying, keyed by database and secret
# hash so repeated form posts do not flood the log.
_previous_cutoff_logged = {}


def previous_secret_for_verification(
        db_path, previous_secret, since_text="",
        override=False, override_until="",
        previous_key_id=None, now=None):
    """The previous secret when it may still verify right
    now, else "" (track BP). Records the first sighting
    when no rotation date is configured, so the grace and
    cutoff clocks start even when the date was omitted.
    Callers pass the result as previous_secret, so past
    fourteen days old-key tokens and fingerprints stop
    verifying in a running process, override permitting,
    while current-key verification is untouched."""
    if not previous_secret:
        return ""
    corrected = corrected_previous_secret_since(
        db_path, previous_secret)
    if corrected:
        since_text = corrected
    first_seen = ""
    try:
        # Always consult the sighting, even with a recorded
        # date, so a late-recorded date cannot extend the
        # window past fourteen days from first sighting.
        first_seen = record_previous_secret_sighting(
            db_path, previous_secret, previous_key_id,
            now=now)
    except sqlite3.Error:
        if parse_previous_since(since_text) is None:
            # No date and no sighting record: fail closed
            # for the previous secret only, so a database
            # fault cannot keep it verifying forever. The
            # current secret is unaffected.
            log.warning(
                "previous secret sighting could not be "
                "recorded and no rotation date is set; "
                "previous secret does not verify")
            return ""
        first_seen = ""
    if previous_secret_verification_allowed(
            previous_secret, since_text, override,
            override_until, first_seen, now=now):
        return previous_secret
    moment = now or timeutil.utc_now()
    key = (str(db_path),
           _previous_secret_hash(previous_secret))
    if _previous_cutoff_logged.get(key) != \
            moment.date().isoformat():
        _previous_cutoff_logged[key] = \
            moment.date().isoformat()
        log.warning(
            "previous secret past the %s-day limit no "
            "longer verifies form tokens or fingerprints; "
            "remove DATAWATCH_SECRET_PREVIOUS, its key "
            "id, its date, and any override, then restart",
            PREVIOUS_SECRET_REFUSE_DAYS)
    return ""


def previous_secret_guard(previous_secret, since_text="",
                          override=False, now=None,
                          override_until="",
                          corrected_since=""):
    """(error, warning) for the previous-secret retirement
    guard (track BO). The rotation window is seven days,
    the longest token or claim life; a previous secret left
    configured past that only widens who can sign tokens.
    With a recorded start date, startup warns loudly after
    seven days and refuses after fourteen unless the
    operator sets the explicit override. An unparseable or
    future date refuses: the guard cannot judge age from
    it, and silently ignoring it would defeat the guard.
    Without a recorded date the age is unknown, so startup
    warns and asks for the date to be recorded. The
    override may carry an expiry date (track BP): an
    unparseable expiry refuses, and past the expiry the
    override no longer holds the window open. A recorded
    correction newer than the environment date is judged
    instead (track BV), so a restart does not refuse on
    a date the operator already corrected; the mismatch
    warning remains until the environment matches."""
    if not previous_secret:
        return "", ""
    until_text = (override_until or "").strip()
    if until_text and parse_previous_since(until_text) \
            is None:
        return (
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL is "
            "not a YYYY-MM-DD date, so the override expiry "
            "cannot be judged. Set it to the last day the "
            "override may hold the rotation window open, "
            "or remove it and the override together."), ""
    override_on = previous_override_effective(
        override, until_text, now=now)
    text = (since_text or "").strip()
    corrected = (corrected_since or "").strip()
    mismatch = ""
    if parse_previous_since(corrected) is not None and (
            parse_previous_since(text) is None
            or corrected > text):
        mismatch = (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is "
            + (text or "not set")
            + " but a corrected rotation date of "
            + corrected
            + " is recorded, so startup judged the "
            "corrected date. Fix "
            "DATAWATCH_SECRET_PREVIOUS_SINCE to match "
            "the correction.")
        text = corrected
    if not text:
        return "", (
            "DATAWATCH_SECRET_PREVIOUS is configured but "
            "DATAWATCH_SECRET_PREVIOUS_SINCE is not set, so "
            "its age is unknown. Record the rotation date "
            "(YYYY-MM-DD) and remove the previous pair "
            "seven days after rotating.")
    if parse_previous_since(text) is None:
        return (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is not a "
            "YYYY-MM-DD date, so the previous secret age "
            "cannot be judged. Set it to the rotation "
            "date, or remove DATAWATCH_SECRET_PREVIOUS to "
            "end the rotation window."), ""
    age = previous_secret_age_days(text, now=now)
    if age < -1:
        today = (now or timeutil.utc_now()).date()
        return (
            "DATAWATCH_SECRET_PREVIOUS_SINCE is "
            f"{text}, in the future (server date "
            f"{today.isoformat()} UTC), so the previous "
            "secret age cannot be judged. Set it to the "
            "rotation date, the date the old secret "
            "became the previous secret, in UTC, or "
            "remove DATAWATCH_SECRET_PREVIOUS, "
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID, and "
            "DATAWATCH_SECRET_PREVIOUS_SINCE to end the "
            "rotation window."), ""
    if age > PREVIOUS_SECRET_REFUSE_DAYS \
            and not override_on:
        expired = (
            " The override expired on "
            f"{until_text}, so it no longer applies."
            if override and until_text else "")
        return (
            "DATAWATCH_SECRET_PREVIOUS has been configured "
            f"for {age} days, past the "
            f"{PREVIOUS_SECRET_REFUSE_DAYS}-day limit."
            + expired + " "
            "Tokens and claims live at most seven days, "
            "so remove DATAWATCH_SECRET_PREVIOUS, "
            "DATAWATCH_SECRET_PREVIOUS_KEY_ID, and "
            "DATAWATCH_SECRET_PREVIOUS_SINCE now and "
            "restart; keep DATAWATCH_SECRET as it is. "
            "Only if a longer window is truly needed, "
            "set DATAWATCH_SECRET_PREVIOUS_OVERRIDE=1 "
            "(exactly 1) and restart, then remove all "
            "four variables together."), ""
    if age > PREVIOUS_SECRET_WARN_DAYS:
        return "", (
            "DATAWATCH_SECRET_PREVIOUS has been configured "
            f"for {age} days, past the seven-day rotation "
            "window. Remove the previous pair; startup "
            f"refuses after {PREVIOUS_SECRET_REFUSE_DAYS} "
            "days unless "
            "DATAWATCH_SECRET_PREVIOUS_OVERRIDE=1 is set."
            + (" " + mismatch if mismatch else ""))
    return "", mismatch


def key_config_error(key_id, previous_secret="",
                     previous_key_id=None,
                     current_secret=""):
    """Plain operator message when the configured key ids
    cannot work, else "". Startup refuses on any message
    (track BN, fail closed): an invalid current id would
    label new tokens with a fallback that matches nothing
    the operator configured, an invalid previous id would
    silently break rotation verification, and duplicate
    ids make the two secret generations indistinguishable.
    The previous id is only judged when a previous secret
    is configured; without one it labels nothing."""
    if not valid_key_id_format(key_id):
        return (
            "DATAWATCH_SECRET_KEY_ID is not a valid key id. "
            "Use 1 to 32 letters, digits, dashes, or "
            "underscores, for example k2027, or unset it to "
            "use the default label current.")
    if previous_secret:
        if current_secret and hmac.compare_digest(
                str(current_secret).strip().encode(
                    "utf-8", "surrogatepass"),
                str(previous_secret).strip().encode(
                    "utf-8", "surrogatepass")):
            return (
                "DATAWATCH_SECRET_PREVIOUS matches "
                "DATAWATCH_SECRET, so the rotation changed "
                "nothing and the old secret still signs new "
                "tokens. Set DATAWATCH_SECRET to a fresh "
                "value with a fresh "
                "DATAWATCH_SECRET_KEY_ID, or remove "
                "DATAWATCH_SECRET_PREVIOUS if no rotation "
                "is in progress.")
        if not valid_key_id_format(previous_key_id):
            return (
                "DATAWATCH_SECRET_PREVIOUS_KEY_ID is not a "
                "valid key id. Set it to the exact label "
                "the previous secret issued tokens under "
                "(1 to 32 letters, digits, dashes, or "
                "underscores), or remove "
                "DATAWATCH_SECRET_PREVIOUS to end the "
                "rotation window.")
        if key_id == previous_key_id:
            return (
                "DATAWATCH_SECRET_KEY_ID matches "
                "DATAWATCH_SECRET_PREVIOUS_KEY_ID, so the "
                "current and previous secret generations "
                "cannot be told apart. Set a fresh label "
                "for the current secret, for example "
                "k2027, and restart.")
    return ""

