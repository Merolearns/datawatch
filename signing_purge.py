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
patch the recorders on signing_purge_meta. The
overlap counts and purge status reads live in
signing_purge_status.py (track KG) and are
re-exported here; patch SIGNING_PURGE_STUCK_SECONDS
there. Leaf dependencies only: dbconn, audit,
signing_purge_meta, signing_purge_status, and the
standard library.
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
from signing_purge_status import (  # noqa: E402,F401
    SIGNING_PURGE_STUCK_SECONDS,
    signing_overlap_counts,
    signing_overlap_purge_status,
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
