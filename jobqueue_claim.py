"""Job queue claiming (track TE).

The two claim paths of the durable job queue moved out
of jobqueue: the fair pick (claim) and the by-id pick
(claim_id) the in-memory fairness shim uses. Both are
atomic under BEGIN IMMEDIATE with a lease, so a crashed
worker's job is reclaimed once its lease expires.
jobqueue re-exports both names and LEASE_SECONDS by
import binding; these are the same objects. Patch
jobqueue_claim for claim internals: patching a moved
name on jobqueue replaces only the facade binding and
does not reach callers who resolved the leaf binding.
The connection factory, clock, and table setup are the
jobqueue_outcome objects, bound directly here.
"""

import datetime
import json

from jobqueue_outcome import _connect, _iso, _now, ensure_table

LEASE_SECONDS = 1800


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
