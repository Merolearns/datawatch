"""Owner timezone: validation, storage, and display formatting.

Extracted from webhook_email_tags.py (track LC);
webhook_email_tags re-exports every name here so existing
callers (store included) are unchanged. This module is
canonical for patching the functions below; rebinding
webhook_email_tags.<name> or store.<name> does not affect
calls inside this module.
"""

from datetime import datetime, timezone

import dbconn

_connect = dbconn.connect
_add_column_if_missing = dbconn.add_column_if_missing


def _init_user_timezone(conn):
    # Owner timezone (track CK): an IANA name such as
    # America/Los_Angeles, or NULL for UTC-only display.
    _add_column_if_missing(conn, "users", "timezone", "TEXT")


def valid_timezone_name(name):
    """True for a real IANA timezone name, checked with zoneinfo."""
    if not name or len(name) > 64:
        return False
    from zoneinfo import available_timezones

    return name in available_timezones()


def set_user_timezone(db_path, user_id, name):
    """Set or clear (name=None or blank) the owner's timezone.

    Raises ValueError for a name zoneinfo does not know, so a
    typo is reported instead of silently showing UTC.
    """
    name = (name or "").strip() or None
    if name is not None and not valid_timezone_name(name):
        raise ValueError("unknown timezone")
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET timezone = ? WHERE id = ?",
            (name, user_id),
        )
    return name


def format_timestamp_in_timezone(iso_utc, name):
    """'YYYY-MM-DD HH:MM' for an ISO UTC time in the named zone.

    Returns None when the zone is unset or unknown, so callers
    fall back to stating UTC.
    """
    if not iso_utc or not valid_timezone_name(name or ""):
        return None
    from zoneinfo import ZoneInfo

    try:
        moment = datetime.fromisoformat(iso_utc)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ZoneInfo(name)).strftime(
        "%Y-%m-%d %H:%M")
