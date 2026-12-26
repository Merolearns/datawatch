"""Durable in-house job queue (track EC).

Webhook deliveries and scheduled fetches used to live in
an in-memory fair queue: a restart lost every queued
alert. Jobs now persist in the app SQLite database, so
queued work survives deploys and crashes. The queue is
bounded (total and per dataset), claims are atomic with
a lease so a crashed worker's job is reclaimed, retries
back off, and exhausted jobs land in a dead-letter state
the ops page can show. No external broker, no new
dependency, no AI provider key: in-house on purpose.
"""

import json

MAX_PENDING_TOTAL = 500
MAX_PENDING_PER_DATASET = 50
MAX_ATTEMPTS = 5
MAX_PAYLOAD_BYTES = 256 * 1024


# Outcome recording and the connection/schema core live
# in jobqueue_outcome; these are the same objects. Patch
# jobqueue_outcome for complete/fail internals.
from jobqueue_outcome import (
    _connect,
    _iso,
    _now,
    complete,  # noqa: F401  (re-exported)
    ensure_table,
    fail,  # noqa: F401  (re-exported)
)


# Reporting and retention live in jobqueue_maintenance;
# these are the same objects. Patch
# jobqueue_maintenance for stats/purge internals.
from jobqueue_maintenance import (  # noqa: F401  (re-exported)
    DEAD_RETENTION_DAYS,
    DONE_RETENTION_DAYS,
    purge,
    stats,
)


# Claiming (the fair pick and the by-id pick) lives in
# jobqueue_claim; these are the same objects. Patch
# jobqueue_claim for claim internals.
from jobqueue_claim import (  # noqa: F401  (re-exported)
    LEASE_SECONDS,
    claim,
    claim_id,
)


def enqueue(db_path, kind, dataset_id, payload,
            dedupe_key=None, max_attempts=MAX_ATTEMPTS,
            run_after=None, max_pending_total=None,
            max_pending_per_dataset=None):
    """Add a job. Returns the job id, the existing id for
    a dedupe hit, or None when a bound is full (the
    caller records the drop, same as the old queue)."""
    if len(json.dumps(payload).encode("utf-8")) \
            > MAX_PAYLOAD_BYTES:
        return None
    now = _now()
    due = run_after or now
    with _connect(db_path) as conn:
        ensure_table(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            if dedupe_key is not None:
                row = conn.execute(
                    "SELECT id, payload_json FROM job_queue"
                    " WHERE dedupe_key = ?"
                    " AND status IN ('pending', 'running')",
                    (dedupe_key,),
                ).fetchone()
                if row is not None:
                    conn.execute("COMMIT")
                    # Same key, different payload is a
                    # caller bug: refuse rather than
                    # silently run the first payload.
                    if json.loads(row["payload_json"]) \
                            != payload:
                        return None
                    return row["id"]
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM job_queue"
                " WHERE status = 'pending' AND kind = ?",
                (kind,),
            ).fetchone()["n"]
            if total >= (max_pending_total
                         or MAX_PENDING_TOTAL):
                conn.execute("COMMIT")
                return None
            if dataset_id is not None:
                per = conn.execute(
                    "SELECT COUNT(*) AS n FROM job_queue"
                    " WHERE dataset_id = ? AND kind = ?"
                    " AND status = 'pending'",
                    (dataset_id, kind),
                ).fetchone()["n"]
                if per >= (max_pending_per_dataset
                           or MAX_PENDING_PER_DATASET):
                    conn.execute("COMMIT")
                    return None
            cursor = conn.execute(
                "INSERT INTO job_queue"
                " (kind, dataset_id, payload_json, status,"
                "  attempts, max_attempts, run_after,"
                "  dedupe_key, created_at, updated_at)"
                " VALUES (?, ?, ?, 'pending', 0, ?, ?, ?,"
                "         ?, ?)",
                (kind, dataset_id, json.dumps(payload),
                 max_attempts, _iso(due), dedupe_key,
                 _iso(now), _iso(now)),
            )
            conn.execute("COMMIT")
            return cursor.lastrowid
        except Exception:  # noqa: BLE001 - deliberate: rollback then re-raise
            conn.execute("ROLLBACK")
            raise
