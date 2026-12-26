"""Purge-run bookkeeping read for the signing
overlap status (track TA).

Extracted from signing_purge_status.py: the
signing_overlap_purge_meta row read that feeds
signing_overlap_purge_status. The block was
previously inline inside the status read, so
no old-path pickle pin applies for the helper
itself and no persisted function pickles are
known in the app. Patch target for the read
is this module; signing_purge_status calls it
through this module object, so patching the
signing_purge_status re-export binding does
not reach the status read. The leaf takes an
open connection and imports nothing.
"""


def _read_purge_meta(conn):
    """Read the purge-run bookkeeping row as a
    plain dict: last completed run stamp and
    count, the in-flight run's start, batch,
    purged, and retry counters, its heartbeat
    stamp, and the last interrupted run's stamp
    and count. Defaults when the meta table or
    its row is missing: stamps and counts None,
    counters zero. An empty stamp is the
    placeholder a first in-flight run inserts
    before any run has completed (track DL),
    never a real time, so it reads as None, and
    a missing last-run stamp clears the count
    with it."""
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
    return {
        "last_run_at": last_run_at,
        "last_count": last_count,
        "run_started_at": run_started_at,
        "run_batches": run_batches,
        "run_purged": run_purged,
        "run_retries": run_retries,
        "run_progress_at": run_progress_at,
        "last_interrupted_at": last_interrupted_at,
        "last_interrupted_purged":
            last_interrupted_purged,
    }
