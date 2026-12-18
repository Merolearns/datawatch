"""Webhook signing overlap status reads (track KG).

Extracted verbatim from signing_purge.py;
signing_purge re-exports every name here so
existing callers are unchanged. Patch target for
SIGNING_PURGE_STUCK_SECONDS as read by the status
read is this module, not signing_purge or signing.
Leaf dependencies only: dbconn and
signing_purge_meta.
"""

import dbconn
from signing_purge_meta import (
    SIGNING_PURGE_INTERRUPTED_SECONDS,
    SIGNING_PURGE_MAX_RETRIES,
    _signing_moment,
)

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

# and a half while expired secrets wait means the
# scheduler is stuck, not merely between runs
# (track DJ).
SIGNING_PURGE_STUCK_SECONDS = 36 * 3600


def signing_overlap_purge_status(db_path, now=None):
    """Overlap counts plus purge visibility for
    the ops page (track DJ): oldest expired age,
    last purge run time and count, and whether
    the scheduler looks stuck. Counts and times
    only, never fingerprints or secrets. None
    when the signing table or overlap columns
    are missing, matching signing_overlap_counts,
    so the page says unavailable instead of a
    misleading zero."""
    moment = _signing_moment(now)
    with _connect(db_path) as conn:
        # One read snapshot (track DJ review), so
        # counts and heartbeat cannot straddle a
        # purge commit.
        conn.execute("BEGIN")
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
            "   THEN 1 ELSE 0 END) AS expired,"
            " MIN(CASE WHEN overlap_until <= ?"
            "   THEN overlap_until END)"
            "   AS oldest_expired,"
            " SUM(CASE WHEN overlap_until IS NULL"
            "   THEN 1 ELSE 0 END) AS no_expiry"
            " FROM webhook_signing_secrets"
            " WHERE previous_secret_enc IS NOT NULL",
            (moment.isoformat(), moment.isoformat(),
             moment.isoformat()),
        ).fetchone()
        last_run_at = None
        last_count = None
        run_started_at = None
        run_batches = 0
        run_purged = 0
        run_retries = 0
        run_progress_at = None
        last_interrupted_at = None
        last_interrupted_purged = None
        if conn.execute(
            "SELECT 1 FROM sqlite_master"
            " WHERE type = 'table'"
            " AND name = 'signing_overlap_purge_meta'"
        ).fetchone():
            meta = conn.execute(
                "SELECT *"
                " FROM signing_overlap_purge_meta"
                " WHERE id = 1").fetchone()
            if meta is not None:
                meta = dict(meta)
                # An empty stamp is the placeholder
                # a first in-flight run inserts
                # before any run has completed
                # (track DL), never a real time.
                last_run_at = meta.get(
                    "last_run_at") or None
                last_count = meta.get("last_count")
                if last_run_at is None:
                    last_count = None
                run_started_at = meta.get(
                    "run_started_at") or None
                run_batches = meta.get(
                    "run_batches") or 0
                run_purged = meta.get(
                    "run_purged") or 0
                run_retries = meta.get(
                    "run_retries") or 0
                run_progress_at = meta.get(
                    "run_progress_at") or None
                last_interrupted_at = meta.get(
                    "last_interrupted_at") or None
                last_interrupted_purged = meta.get(
                    "last_interrupted_purged")
    expired = row["expired"] or 0

    def _age(value):
        # Malformed or far-future stamps are a
        # degraded state, never a negative age
        # that suppresses the warning (track DJ
        # review).
        try:
            return int((moment - _signing_moment(
                value)).total_seconds())
        except (TypeError, ValueError):
            return None

    oldest_age = (_age(row["oldest_expired"])
                  if row["oldest_expired"] else None)
    last_age = _age(last_run_at) if last_run_at \
        else None
    # Interrupted is measured from the last batch
    # heartbeat, not the start (track DL review):
    # a long healthy purge keeps moving it.
    heartbeat = run_progress_at or run_started_at
    run_age = _age(heartbeat) if heartbeat else None
    degraded_time = bool(
        (row["oldest_expired"]
         and oldest_age is None)
        or (last_run_at and last_age is None)
        or (heartbeat and run_age is None)
        or (last_age is not None and last_age < -300)
        or (run_age is not None and run_age < -300)
        or (oldest_age is not None
            and oldest_age < -300))
    if oldest_age is not None:
        oldest_age = max(0, oldest_age)
    if last_age is not None:
        last_age = max(0, last_age)
    if run_age is not None:
        run_age = max(0, run_age)
    # A started run that never recorded completion
    # is interrupted once it is older than any
    # healthy purge takes (track DL); younger than
    # that it is simply in progress. A malformed
    # start stamp counts as interrupted, never as
    # healthy silence.
    interrupted = bool(run_started_at) and (
        run_age is None
        or run_age
        > SIGNING_PURGE_INTERRUPTED_SECONDS)
    in_progress = bool(run_started_at) \
        and not interrupted
    retries_exhausted = interrupted and (
        run_retries >= SIGNING_PURGE_MAX_RETRIES)
    # Stuck also when the oldest expired secret
    # already predates the last completed purge
    # (track DJ review): that run should have
    # removed it, so waiting out the 36 hours
    # would only hide a failing purge. Five
    # minutes of grace covers a secret expiring
    # while a purge batch was in flight.
    missed_by_purge = bool(expired) and (
        last_age is not None
        and oldest_age is not None
        and oldest_age > last_age + 300)
    stuck = bool(expired) and (
        last_age is None
        or last_age > SIGNING_PURGE_STUCK_SECONDS
        or missed_by_purge
        or degraded_time)
    # Heartbeat staleness is its own degraded
    # state (track DJ review): a dead scheduler
    # is visible before the first secret expires.
    heartbeat_stale = (
        degraded_time
        or (last_age is not None
            and last_age
            > SIGNING_PURGE_STUCK_SECONDS))
    return {
        "active": row["active"] or 0,
        "expired_pending": expired,
        "oldest_expired_until": row["oldest_expired"],
        "oldest_expired_age_seconds": oldest_age,
        "last_purge_at": last_run_at,
        "last_purge_count": last_count,
        "last_purge_age_seconds": last_age,
        "missed_by_purge": missed_by_purge,
        "no_expiry": row["no_expiry"] or 0,
        "degraded_time": degraded_time,
        "heartbeat_stale": heartbeat_stale,
        "stuck": stuck,
        "run_started_at": run_started_at,
        "run_batches": run_batches,
        "run_purged": run_purged,
        "run_retries": run_retries,
        "run_age_seconds": run_age,
        "in_progress": in_progress,
        "interrupted": interrupted,
        "retries_exhausted": retries_exhausted,
        "max_retries": SIGNING_PURGE_MAX_RETRIES,
        "run_progress_at": run_progress_at,
        "last_interrupted_at": last_interrupted_at,
        "last_interrupted_purged":
            last_interrupted_purged,
    }
