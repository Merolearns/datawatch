"""Queue reporting and retention (track QA).

stats() and purge() are the read side of the durable
job queue: stats reports counts by status plus the
oldest pending age for the ops page (counts only, never
payloads), and purge drops done and dead rows past
their retention windows. Both moved out of jobqueue
verbatim; jobqueue re-exports them, so existing callers
(the ops note reads stats through jobqueue, the
scheduler calls purge through jobqueue) are unchanged.

The leaf binds the connection, clock, and schema
helpers from jobqueue_outcome, their canonical home,
so they are the identical objects jobqueue re-exports.
The retention windows live here now and jobqueue
re-exports them by identity. Patch
jobqueue_maintenance for stats and purge internals;
patching jobqueue.stats or jobqueue.purge replaces the
public entry points, as before.
"""

import datetime
import sqlite3

from jobqueue_outcome import _connect, _iso, _now, ensure_table

DONE_RETENTION_DAYS = 7
DEAD_RETENTION_DAYS = 30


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
