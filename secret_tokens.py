"""Secret rotation machinery (tracks FC, FZ, and GD).

Extracted verbatim from store.py; store re-exports every name
here so existing callers are unchanged. Leaf module: imports
dbconn, timeutil, audit, reauth (sighting schema), and the
standard library only. create_dataset_once stays in store.py
because it inserts datasets; it calls the claim helpers here
through the store re-exports. The logger keeps the historical
"store" name so log filters and tests are unchanged.
"""

import hmac
import logging
import sqlite3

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



# Track GD: previous-secret sighting and alert machinery
# lives in previous_secret; re-exported here so store and
# other callers are unchanged.
import previous_secret as _previous_secret_module
PREVIOUS_SECRET_WARN_DAYS = _previous_secret_module.PREVIOUS_SECRET_WARN_DAYS
PREVIOUS_SECRET_REFUSE_DAYS = _previous_secret_module.PREVIOUS_SECRET_REFUSE_DAYS
PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS = _previous_secret_module.PREVIOUS_SECRET_SIGHTING_RETENTION_DAYS
PREVIOUS_OVERRIDE_ESCALATION_DAYS = _previous_secret_module.PREVIOUS_OVERRIDE_ESCALATION_DAYS
PREVIOUS_SECRET_SIGHTING_GRACE_DAYS = _previous_secret_module.PREVIOUS_SECRET_SIGHTING_GRACE_DAYS
PREVIOUS_SECRET_ALERT_SNOOZE_DAYS = _previous_secret_module.PREVIOUS_SECRET_ALERT_SNOOZE_DAYS
parse_previous_since = _previous_secret_module.parse_previous_since
previous_secret_age_days = _previous_secret_module.previous_secret_age_days
previous_override_effective = _previous_secret_module.previous_override_effective
previous_secret_verification_allowed = _previous_secret_module.previous_secret_verification_allowed
_previous_secret_hash = _previous_secret_module._previous_secret_hash
record_previous_secret_sighting = _previous_secret_module.record_previous_secret_sighting
previous_secret_first_seen = _previous_secret_module.previous_secret_first_seen
purge_stale_previous_secret_sightings = _previous_secret_module.purge_stale_previous_secret_sightings
claim_previous_secret_alert = _previous_secret_module.claim_previous_secret_alert
mark_previous_secret_alert_sent = _previous_secret_module.mark_previous_secret_alert_sent
snooze_previous_secret_alert = _previous_secret_module.snooze_previous_secret_alert
void_previous_secret_alert_snooze = _previous_secret_module.void_previous_secret_alert_snooze
previous_secret_alert_snoozed_until = _previous_secret_module.previous_secret_alert_snoozed_until
_snoozed_until_for_hash = _previous_secret_module._snoozed_until_for_hash
correct_previous_secret_since = _previous_secret_module.correct_previous_secret_since
corrected_previous_secret_since = _previous_secret_module.corrected_previous_secret_since
recent_overdue_previous_secrets = _previous_secret_module.recent_overdue_previous_secrets
claim_combined_previous_secret_alert = _previous_secret_module.claim_combined_previous_secret_alert
mark_combined_previous_secret_alert_sent = _previous_secret_module.mark_combined_previous_secret_alert_sent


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

