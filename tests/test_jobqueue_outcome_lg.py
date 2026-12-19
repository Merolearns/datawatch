"""Track LG pins: job outcome recording lives in
jobqueue_outcome."""

import sqlite3
import subprocess
import sys

import jobqueue
import jobqueue_outcome

MOVED = [
    "_now",
    "_iso",
    "_connect",
    "ensure_table",
    "complete",
    "fail",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(jobqueue, name) is getattr(
            jobqueue_outcome, name), name


def test_leaf_imports_without_resident():
    code = (
        "import sys, jobqueue_outcome; "
        "assert 'jobqueue' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_outcome_round_trip(tmp_path):
    db = str(tmp_path / "q.db")
    job_id = jobqueue.enqueue(
        db, "webhook", 1, {"url": "https://x.example",
                           "payload": {}, "alert_id": 1})
    job = jobqueue.claim(db)
    assert job["id"] == job_id
    jobqueue_outcome.complete(db, job["id"], job["claimed_at"])
    stats = jobqueue.stats(db)
    assert stats["done"] == 1 and stats["running"] == 0
    # Completion scrubs the payload (it can name a URL).
    with jobqueue_outcome._connect(db) as conn:
        row = conn.execute(
            "SELECT payload_json FROM job_queue WHERE id = ?",
            (job_id,)).fetchone()
    assert row["payload_json"] == "{}"
    # Failure retries with backoff, then dead-letters and
    # scrubs on death.
    retry_id = jobqueue.enqueue(db, "webhook", 2, {"a": 1})
    job = jobqueue.claim(db)
    assert job["id"] == retry_id
    assert jobqueue_outcome.fail(db, job, "boom") == "retry"
    assert jobqueue.stats(db)["pending"] == 1
    dead_id = jobqueue.enqueue(
        db, "webhook", 3, {"b": 2}, max_attempts=1)
    claimed = None
    for _ in range(10):
        candidate = jobqueue.claim(db)
        if candidate is None or candidate["id"] == dead_id:
            claimed = candidate
            break
        jobqueue.complete(db, candidate["id"],
                          candidate["claimed_at"])
    assert claimed is not None and claimed["id"] == dead_id
    assert jobqueue.fail(db, claimed, "boom") == "dead"
    assert jobqueue.stats(db)["dead"] == 1


def test_leaf_patch_bites_outcome_calls(tmp_path, monkeypatch):
    db = str(tmp_path / "down.db")
    job_id = jobqueue.enqueue(db, "webhook", 1, {"a": 1})
    job = jobqueue.claim(db)
    assert job["id"] == job_id

    def down(_db_path):
        raise sqlite3.OperationalError("database down")

    monkeypatch.setattr(jobqueue_outcome, "_connect", down)
    for call in (
            lambda: jobqueue.complete(db, job["id"]),
            lambda: jobqueue.fail(db, job, "boom")):
        try:
            call()
            raised = False
        except sqlite3.OperationalError:
            raised = True
        assert raised
