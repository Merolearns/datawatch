"""Previous-secret startup guard and key config check.

Extracted verbatim from secret_tokens.py (track ME);
secret_tokens and store re-export both names identically so
existing callers are unchanged. Leaf module: imports
previous_secret (rotation dates and windows), create_tokens
(key id format), timeutil, and the standard library only;
never imports secret_tokens or store. This module is the
patch target for previous_secret_guard and key_config_error.
"""

import hmac

import create_tokens as _create_tokens_module
import previous_secret as _previous_secret_module
import timeutil

PREVIOUS_SECRET_WARN_DAYS = \
    _previous_secret_module.PREVIOUS_SECRET_WARN_DAYS
PREVIOUS_SECRET_REFUSE_DAYS = \
    _previous_secret_module.PREVIOUS_SECRET_REFUSE_DAYS
parse_previous_since = _previous_secret_module.parse_previous_since
previous_secret_age_days = \
    _previous_secret_module.previous_secret_age_days
previous_override_effective = \
    _previous_secret_module.previous_override_effective
valid_key_id_format = _create_tokens_module.valid_key_id_format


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
