"""Single UTC timestamp helper set for every module (track EH).

Before this module, five modules defined their own now helpers
(store._utc_now and events.now returning ISO strings; jobqueue,
pilot, and recurring _now returning datetimes) and 81 call sites
spelled datetime.now(timezone.utc) inline in three variants.
health carried its own tolerant ISO parser and jobqueue its own
iso formatter. One definition here keeps the stored format
(isoformat with +00:00 offset) and the naive-means-UTC parse rule
identical everywhere.

This module imports nothing from the application, so every module
can use it without import cycles, the same pattern as dbconn.
"""

import datetime


def utc_now():
    """Current moment as an aware UTC datetime."""
    return datetime.datetime.now(datetime.timezone.utc)


def utc_now_iso():
    """Current moment as the stored ISO string (+00:00 offset)."""
    return utc_now().isoformat()


def iso(moment):
    """Format a datetime as the stored ISO string."""
    return moment.isoformat()


def parse_iso(value):
    """Parse a stored ISO timestamp; naive means UTC; None if bad."""
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed
