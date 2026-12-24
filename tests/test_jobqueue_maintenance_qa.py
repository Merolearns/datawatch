"""Track QA pins: queue reporting and retention split.

stats() and purge() moved from jobqueue into the
jobqueue_maintenance leaf; jobqueue re-exports them.
These pins hold the identity chain, the leaf isolation,
the pickle paths, and the round-trip behavior.
"""

import datetime
import inspect
import pickle
import subprocess
import sys

import jobqueue
import jobqueue_maintenance
import jobqueue_outcome


def test_reexport_identity():
    assert jobqueue.stats is jobqueue_maintenance.stats
    assert jobqueue.purge is jobqueue_maintenance.purge


def test_retention_constants_identity_and_values():
    assert jobqueue.DONE_RETENTION_DAYS \
        == jobqueue_maintenance.DONE_RETENTION_DAYS == 7
    assert jobqueue.DEAD_RETENTION_DAYS \
        == jobqueue_maintenance.DEAD_RETENTION_DAYS == 30


def test_leaf_collaborators_are_canonical():
    leaf = jobqueue_maintenance
    assert leaf._connect is jobqueue_outcome._connect
    assert leaf._now is jobqueue_outcome._now
    assert leaf._iso is jobqueue_outcome._iso
    assert leaf.ensure_table is jobqueue_outcome.ensure_table


def test_signatures_match():
    for name in ("stats", "purge"):
        assert inspect.signature(getattr(jobqueue, name)) \
            == inspect.signature(
                getattr(jobqueue_maintenance, name))


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import jobqueue_maintenance\n"
        "assert 'jobqueue' not in sys.modules\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(jobqueue_maintenance.stats)
    assert b"jobqueue_maintenance" in blob
    assert pickle.loads(blob) is jobqueue_maintenance.stats


def test_old_path_pickle_resolves_through_reexport():
    func = jobqueue_maintenance.purge
    original = func.__module__
    try:
        func.__module__ = "jobqueue"
        blob = pickle.dumps(func)
    finally:
        func.__module__ = original
    assert pickle.loads(blob) is jobqueue.purge


def test_stats_round_trip(tmp_path):
    db = str(tmp_path / "queue.db")
    assert jobqueue.stats(db)["pending"] == 0
    jobqueue.enqueue(db, "webhook", 1, {"url": "https://x"})
    jobqueue.enqueue(db, "webhook", 2, {"url": "https://y"})
    result = jobqueue.stats(db)
    assert result["pending"] == 2
    assert result["oldest_pending_seconds"] is not None
    assert result["oldest_pending_seconds"] >= 0
    job = jobqueue.claim(db)
    jobqueue.complete(db, job["id"], job["claimed_at"])
    result = jobqueue.stats(db)
    assert result["pending"] == 1
    assert result["done"] == 1


def test_stats_dead_errors_round_trip(tmp_path):
    db = str(tmp_path / "queue.db")
    jobqueue.enqueue(db, "webhook", 1, {"url": "https://x"},
                     max_attempts=1)
    job = jobqueue.claim(db)
    outcome = jobqueue.fail(db, job, "timeout")
    assert outcome == "dead"
    result = jobqueue.stats(db)
    assert result["dead"] == 1
    assert result["dead_errors"] == {"timeout": 1}


def test_stats_unavailable_path(tmp_path):
    db = str(tmp_path / "missing-dir" / "queue.db")
    result = jobqueue.stats(db)
    assert result["unavailable"] is True
    assert result["pending"] == 0


def _seed_old_rows(db):
    now = jobqueue_outcome._now()
    old_done = jobqueue_outcome._iso(
        now - datetime.timedelta(days=8))
    old_dead = jobqueue_outcome._iso(
        now - datetime.timedelta(days=31))
    fresh = jobqueue_outcome._iso(now)
    with jobqueue_outcome._connect(db) as conn:
        jobqueue_outcome.ensure_table(conn)
        for status, stamp in (("done", old_done),
                              ("dead", old_dead),
                              ("done", fresh)):
            conn.execute(
                "INSERT INTO job_queue"
                " (kind, dataset_id, payload_json, status,"
                "  attempts, max_attempts, run_after,"
                "  dedupe_key, created_at, updated_at)"
                " VALUES ('webhook', 1, '{}', ?, 1, 5, ?,"
                "         NULL, ?, ?)",
                (status, stamp, stamp, stamp),
            )
        conn.commit()


def test_purge_round_trip(tmp_path):
    db = str(tmp_path / "queue.db")
    _seed_old_rows(db)
    removed = jobqueue.purge(db)
    assert removed == 2
    result = jobqueue.stats(db)
    assert result["done"] == 1
    assert result["dead"] == 0
    assert jobqueue.purge(db) == 0
