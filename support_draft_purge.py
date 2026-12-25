"""Expired support draft purge (track SQ).

Extracted verbatim from support_routes.py: the daily purge of
expired operator drafts (live versions past the draft age
limit, discarded versions past the undo window). The body is
unchanged. It binds the support schema connection from
support_schema and the clock plus the age constants from
support_drafts, the identical objects support_routes binds,
so behavior is exactly as before. support_routes re-exports
purge_expired_drafts so every existing caller (pilot and the
scheduler purge wrapper) is unchanged. Patch
support_draft_purge for the purge body; patching the
support_routes re-export replaces only that facade binding
and does not reach callers who resolved the leaf binding.
The moved function pickles under this module path, which did
not exist before; old-path pickles resolve through the
support_routes re-export. No persisted function pickles are
known in the app.
"""

import datetime

from support_drafts import DRAFT_MAX_AGE_DAYS, DRAFT_UNDO_MINUTES, _now
from support_schema import _connect


def purge_expired_drafts(db_path, now=None):
    """Delete expired drafts of every operator (track BQ).

    Live versions past DRAFT_MAX_AGE_DAYS and discarded
    versions past the undo window. Run daily by the
    scheduler so rows do not linger until the next admin
    page load. Returns how many rows were deleted; callers
    log the count only, never draft text.
    """
    now = now or _now()
    live_cutoff = (now - datetime.timedelta(
        days=DRAFT_MAX_AGE_DAYS)).isoformat()
    undo_cutoff = (now - datetime.timedelta(
        minutes=DRAFT_UNDO_MINUTES)).isoformat()
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM support_drafts WHERE"
            " (discarded_at IS NULL AND created_at < ?)"
            " OR (discarded_at IS NOT NULL"
            "     AND discarded_at < ?)",
            (live_cutoff, undo_cutoff))
        conn.commit()
        return cur.rowcount
