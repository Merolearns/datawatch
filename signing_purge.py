"""Webhook signing overlap purge machinery (track GX).

Extracted verbatim from signing.py; signing re-exports
every name here so existing callers are unchanged. The
purge run record, its constants, and the shared
_signing_moment helper live in signing_purge_meta.py
(track IH) and are re-exported here; this module
imports them back for the purge loop and status read,
which keeps the dependency one-way. Patch target for
_purge_expired_overlap and for SIGNING_PURGE_BATCH as
read by the purge loop is this module, not signing;
patch the recorders on signing_purge_meta. Leaf
dependencies only: dbconn, audit, signing_purge_meta,
and the standard library.
"""

import sqlite3

import audit as _audit_module
import dbconn
from signing_purge_meta import (  # noqa: E402,F401
    SIGNING_PURGE_BATCH,
    SIGNING_PURGE_INTERRUPTED_SECONDS,
    SIGNING_PURGE_MAX_RETRIES,
    _ensure_signing_purge_meta,
    _record_signing_purge_progress,
    _record_signing_purge_run,
    _record_signing_purge_start,
    _signing_moment,
)

_audit = _audit_module._audit
_connect = dbconn.connect



def _ensure_signing_columns(conn):
    # Databases created before track DC gain the
    # overlap columns on first signing access, so a
    # deploy never waits on a separate migration.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'webhook_signing_secrets'"
    ).fetchone():
        return False
    columns = [row["name"] for row in conn.execute(
        "PRAGMA table_info(webhook_signing_secrets)")]
    for column in ("previous_secret_enc",
                   "previous_fingerprint",
                   "overlap_until"):
        if column not in columns:
            try:
                conn.execute(
                    "ALTER TABLE webhook_signing_secrets"
                    f" ADD COLUMN {column} TEXT")
            except sqlite3.OperationalError:
                # A concurrent first access added it;
                # migration is idempotent, proceed
                # (track DC review).
                columns = [row["name"] for row in
                           conn.execute(
                               "PRAGMA table_info("
                               "webhook_signing_secrets)")]
                if column not in columns:
                    raise
    return True


def _purge_expired_overlap(conn, dataset_id, moment):
    """Clear a previous secret whose overlap window
    has ended, audited once. The conditional update
    is the claim, so concurrent readers cannot audit
    the same expiry twice (track DC)."""
    row = conn.execute(
        "SELECT previous_fingerprint, overlap_until"
        " FROM webhook_signing_secrets"
        " WHERE dataset_id = ?", (dataset_id,),
    ).fetchone()
    if (row is None or not row["overlap_until"]
            or row["overlap_until"] > moment.isoformat()):
        return False
    cur = conn.execute(
        "UPDATE webhook_signing_secrets SET"
        " previous_secret_enc = NULL,"
        " previous_fingerprint = NULL,"
        " overlap_until = NULL"
        " WHERE dataset_id = ? AND overlap_until = ?"
        " AND previous_fingerprint IS ?",
        (dataset_id, row["overlap_until"],
         row["previous_fingerprint"]))
    if cur.rowcount:
        _audit(
            conn, "webhook_signing_overlap_expired",
            "Webhook signing overlap ended at its "
            "scheduled time",
            dataset_id=dataset_id,
            previous_fingerprint=(
                row["previous_fingerprint"]),
            overlap_until=row["overlap_until"])
    return cur.rowcount > 0


def purge_expired_signing_overlaps(db_path, now=None,
                                   retry=False):
    """Clear every previous signing secret whose
    overlap window has ended, audited once each
    (track DF). Dormant datasets used to keep the
    encrypted previous secret until their next
    signing access; the scheduler runs this daily
    so expiry removes it on schedule. Active
    overlaps are untouched. Returns the count
    purged by this attempt. The run time and
    count are persisted (track DJ) even when
    nothing was expired, so the ops page can tell
    a quiet purge from a scheduler that stopped
    running. The start and per-batch progress are
    persisted too (track DL): a crash after some
    batches commit leaves a partial record the
    ops page can name and the scheduler can retry
    within the hour, bounded, instead of no
    record at all. The expiry cutoff is fixed at
    the run start, so scope never expands
    mid-run. A second purge while one owns the
    record with a fresh heartbeat refuses and
    returns 0."""
    moment = _signing_moment(now)
    purged = 0
    batches = 0
    with _connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not _ensure_signing_columns(conn):
            # No signing table: counts stay
            # unavailable and no run is recorded,
            # so a missing table is never masked
            # by a fresh purge time (track DJ).
            # The ops page names the missing
            # table as needing operator
            # attention, so this is not silent.
            return 0
        claim = _record_signing_purge_start(
            conn, moment, retry)
    if claim is None:
        return 0
    token, base_batches, base_purged = claim
    # Bounded batches, each its own transaction
    # (track DF review): a large backlog never holds
    # the write lock against rotations for long, and
    # one bad row cannot roll back every purge.
    while True:
        with _connect(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            dataset_ids = [row["dataset_id"] for row in
                           conn.execute(
                "SELECT dataset_id"
                " FROM webhook_signing_secrets"
                " WHERE overlap_until IS NOT NULL"
                " AND overlap_until <= ?"
                " ORDER BY overlap_until LIMIT ?",
                (moment.isoformat(),
                 SIGNING_PURGE_BATCH))]
            if not dataset_ids:
                # Completion count is cumulative
                # across retries of the logical
                # run (track DL review), so a
                # crash after the final batch
                # cannot record a misleading zero.
                _record_signing_purge_run(
                    conn, moment,
                    base_purged + purged, token)
                return purged
            for dataset_id in dataset_ids:
                if _purge_expired_overlap(
                        conn, dataset_id, moment):
                    purged += 1
            batches += 1
            _record_signing_purge_progress(
                conn, token, base_batches + batches,
                base_purged + purged, moment)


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
