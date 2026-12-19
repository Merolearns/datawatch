"""Job outcome recording for the durable queue (track LG).

Claiming a job is only half the lifecycle: when a worker
finishes, the outcome has to be written back durably.
complete() marks a job done and scrubs its payload (webhook
jobs carry the destination URL, which must not sit in the
queue table after delivery); fail() retries with backoff
or dead-letters an exhausted job. This leaf also hosts the
queue connection and schema core (_connect, ensure_table,
_now, _iso) that the outcome writes and the resident
jobqueue module share: jobqueue imports them back from
here, so patch jobqueue_outcome, not jobqueue, for
leaf-internal calls.
"""

import datetime
import sqlite3

import timeutil


def _now():
    return timeutil.utc_now()


def _iso(moment):
    return timeutil.iso(moment)


def _connect(db_path):
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def ensure_table(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS job_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            dataset_id INTEGER,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            run_after TEXT NOT NULL,
            claimed_at TEXT,
            dedupe_key TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS job_queue_dedupe"
        " ON job_queue(dedupe_key)"
        " WHERE dedupe_key IS NOT NULL"
        " AND status IN ('pending', 'running')"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS job_queue_due"
        " ON job_queue(status, run_after, id)"
    )


def complete(db_path, job_id, claimed_at=None):
    now = _iso(_now())
    with _connect(db_path) as conn:
        ensure_table(conn)
        # Scrub the payload on completion: webhook jobs
        # carry the destination URL, which must not sit
        # in the queue table after delivery.
        conn.execute(
            "UPDATE job_queue SET status = 'done',"
            " payload_json = '{}',"
            " claimed_at = NULL, last_error = NULL,"
            " updated_at = ? WHERE id = ?"
            " AND status = 'running'"
            " AND (? IS NULL OR claimed_at = ?)",
            (now, job_id, claimed_at, claimed_at),
        )
        conn.commit()


def fail(db_path, job, error_type):
    """Retry with backoff, or dead-letter when attempts
    are exhausted. Returns 'retry' or 'dead'."""
    now = _now()
    if job["attempts"] >= job["max_attempts"]:
        status, run_after = "dead", _iso(now)
        outcome = "dead"
    else:
        delay = min(3600, 30 * (2 ** (job["attempts"] - 1)))
        status = "pending"
        run_after = _iso(now + datetime.timedelta(seconds=delay))
        outcome = "retry"
    with _connect(db_path) as conn:
        ensure_table(conn)
        conn.execute(
            "UPDATE job_queue SET status = ?,"
            " payload_json = CASE WHEN ? = 'dead'"
            " THEN '{}' ELSE payload_json END,"
            " claimed_at = NULL, run_after = ?,"
            " last_error = ?, updated_at = ?"
            " WHERE id = ? AND status = 'running'"
            " AND (? IS NULL OR claimed_at = ?)",
            (status, status, run_after,
             str(error_type)[:200],
             _iso(now), job["id"],
             job.get("claimed_at"), job.get("claimed_at")),
        )
        conn.commit()
    return outcome

