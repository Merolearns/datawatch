"""Webhook signing overlap counts read (track QW).

Extracted verbatim from signing_purge_status.py;
signing_purge_status re-exports the name here so
existing callers are unchanged. Leaf dependencies
only: dbconn and signing_purge_meta. Patch target
for the counts read is this module, not
signing_purge_status, signing_purge, or signing.
"""

import dbconn
from signing_purge_meta import _signing_moment

_connect = dbconn.connect


def signing_overlap_counts(db_path, now=None):
    """Active and expired-pending-purge overlap
    counts for the ops page (track DF), counts
    only, never fingerprints or secrets. None
    when the signing table or overlap columns are
    missing, so the page says unavailable instead
    of a misleading zero (track DF review)."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'webhook_signing_secrets'"
        ).fetchone():
            return None
        columns = [row["name"] for row in conn.execute(
            "PRAGMA table_info("
            "webhook_signing_secrets)")]
        if "overlap_until" not in columns:
            return None
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN overlap_until > ?"
            "   THEN 1 ELSE 0 END) AS active,"
            " SUM(CASE WHEN overlap_until <= ?"
            "   THEN 1 ELSE 0 END) AS expired"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL"
            " AND overlap_until IS NOT NULL",
            (moment.isoformat(), moment.isoformat()),
        ).fetchone()
    return {"active": row["active"] or 0,
            "expired_pending": row["expired"] or 0}
