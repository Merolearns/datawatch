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

import datetime
import json
import sqlite3

MAX_PENDING_TOTAL = 500
MAX_PENDING_PER_DATASET = 50
MAX_ATTEMPTS = 5
LEASE_SECONDS = 1800
DONE_RETENTION_DAYS = 7
DEAD_RETENTION_DAYS = 30
MAX_PAYLOAD_BYTES = 256 * 1024


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(moment):
    return moment.isoformat()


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


def claim(db_path, kinds=None, now=None):
    """Atomically claim the next due job, fair across
    datasets: a dataset with a job already running goes
    behind datasets with none. Stale running jobs (lease
    expired, worker presumed dead) return to pending
    first. Returns a job dict or None."""
    now = now or _now()
    stale_before = _iso(
        now - datetime.timedelta(seconds=LEASE_SECONDS))
    with _connect(db_path) as conn:
        ensure_table(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE job_queue SET status = 'pending',"
                " claimed_at = NULL, updated_at = ?"
                " WHERE status = 'running'"
                " AND claimed_at IS NOT NULL"
                " AND claimed_at <= ?",
                (_iso(now), stale_before),
            )
            kind_filter = ""
            params = [_iso(now)]
            if kinds:
                kind_filter = (
                    " AND kind IN ("
                    + ",".join("?" * len(kinds)) + ")")
                params.extend(kinds)
            row = conn.execute(
                "SELECT j.*,"
                " (SELECT COUNT(*) FROM job_queue r"
                "  WHERE r.status = 'running'"
                "  AND r.dataset_id IS j.dataset_id)"
                "  AS running_for_dataset"
                " FROM job_queue j"
                " WHERE j.status = 'pending'"
                " AND j.run_after <= ?"
                " AND NOT EXISTS (SELECT 1 FROM job_queue r2"
                "  WHERE r2.status = 'running'"
                "  AND r2.kind = j.kind"
                "  AND r2.dataset_id IS j.dataset_id"
                "  AND j.dataset_id IS NOT NULL)"
                + kind_filter +
                " ORDER BY running_for_dataset ASC,"
                " j.run_after ASC, j.id ASC LIMIT 1",
                params,
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            conn.execute(
                "UPDATE job_queue SET status = 'running',"
                " claimed_at = ?, attempts = attempts + 1,"
                " updated_at = ? WHERE id = ?"
                " AND status = 'pending'",
                (_iso(now), _iso(now), row["id"]),
            )
            conn.execute("COMMIT")
            job = dict(row)
            job.pop("running_for_dataset", None)
            job["attempts"] += 1
            job["status"] = "running"
            job["claimed_at"] = _iso(now)
            job["payload"] = json.loads(job.pop("payload_json"))
            return job
        except Exception:  # noqa: BLE001 - deliberate: rollback then re-raise
            conn.execute("ROLLBACK")
            raise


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


def stats(db_path):
    """Counts by status plus oldest pending age seconds.
    Counts only, never payloads (payloads can name
    webhook URLs)."""
    now = _now()
    result = {"pending": 0, "running": 0, "done": 0,
              "dead": 0, "oldest_pending_seconds": None,
              "dead_errors": {}}
    try:
        with _connect(db_path) as conn:
            ensure_table(conn)
            for row in conn.execute(
                    "SELECT status, COUNT(*) AS n,"
                    " MIN(created_at) AS oldest"
                    " FROM job_queue GROUP BY status"):
                result[row["status"]] = row["n"]
                if row["status"] == "pending" and row["oldest"]:
                    oldest = datetime.datetime.fromisoformat(
                        row["oldest"])
                    result["oldest_pending_seconds"] = max(
                        0, int((now - oldest).total_seconds()))
            for row in conn.execute(
                    "SELECT last_error, COUNT(*) AS n"
                    " FROM job_queue WHERE status = 'dead'"
                    " GROUP BY last_error"):
                result["dead_errors"][
                    row["last_error"] or "unknown"] = row["n"]
    except sqlite3.Error:
        result["unavailable"] = True
    return result


def purge(db_path):
    """Drop old done/dead rows. Returns rows removed."""
    now = _now()
    done_before = _iso(now - datetime.timedelta(
        days=DONE_RETENTION_DAYS))
    dead_before = _iso(now - datetime.timedelta(
        days=DEAD_RETENTION_DAYS))
    with _connect(db_path) as conn:
        ensure_table(conn)
        cursor = conn.execute(
            "DELETE FROM job_queue WHERE"
            " (status = 'done' AND updated_at <= ?)"
            " OR (status = 'dead' AND updated_at <= ?)",
            (done_before, dead_before),
        )
        conn.commit()
        return cursor.rowcount


def claim_id(db_path, job_id, now=None):
    """Claim one specific pending job (the in-memory
    fairness shim already chose the order). Returns the
    job dict, or None when another drainer took it."""
    now = now or _now()
    with _connect(db_path) as conn:
        ensure_table(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT * FROM job_queue WHERE id = ?"
                " AND status = 'pending'", (job_id,),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            conn.execute(
                "UPDATE job_queue SET status = 'running',"
                " claimed_at = ?, attempts = attempts + 1,"
                " updated_at = ? WHERE id = ?",
                (_iso(now), _iso(now), job_id),
            )
            conn.execute("COMMIT")
            job = dict(row)
            job["attempts"] += 1
            job["status"] = "running"
            job["claimed_at"] = _iso(now)
            job["payload"] = json.loads(job.pop("payload_json"))
            return job
        except Exception:  # noqa: BLE001 - deliberate: rollback then re-raise
            conn.execute("ROLLBACK")
            raise
