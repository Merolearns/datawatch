"""Track DL: purge partial record.

A purge that crashes after some batches commit
now leaves a partial record (start time, batches,
purged count) instead of no record at all. The
ops page distinguishes an interrupted run from a
completed or in-progress one, and the scheduler
retries it within the hour, bounded.
"""

from datetime import datetime, timedelta, timezone

import pytest

import monitor
import signing_purge
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}
T0 = datetime(2026, 12, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-dl")
    yield


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={
        "username": "owner",
        "password": "password123"})
    with store._connect(app.config["DB_PATH"]) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1"
            " WHERE username = 'owner'")
    return client


def _expired(db, name):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], name, CONTRACT)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_old_" + name, now=T0)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_new_" + name,
        overlap_seconds=3600, now=T0)
    return dataset_id


def _crash_after_first_batch(db, monkeypatch):
    """Three expired overlaps, batch size two, the
    third purge raises: batch one commits, batch
    two rolls back."""
    for name in ("a", "b", "c"):
        _expired(db, name)
    monkeypatch.setattr(
        signing_purge, "SIGNING_PURGE_BATCH", 2)
    real = store._purge_expired_overlap
    calls = [0]

    def flaky(conn, dataset_id, moment):
        calls[0] += 1
        if calls[0] > 2:
            raise RuntimeError("boom")
        return real(conn, dataset_id, moment)

    monkeypatch.setattr(
        signing_purge, "_purge_expired_overlap", flaky)
    later = T0 + timedelta(seconds=3601)
    with pytest.raises(RuntimeError):
        store.purge_expired_signing_overlaps(
            db, now=later)
    monkeypatch.setattr(
        signing_purge, "_purge_expired_overlap", real)
    return later


def test_partial_record_and_retry_resumes(
        client, db, monkeypatch):
    later = _crash_after_first_batch(db, monkeypatch)
    status = store.signing_overlap_purge_status(
        db, now=later)
    # The partial record names the committed batch;
    # the rolled-back batch is not claimed, and no
    # completion is recorded.
    assert status["run_started_at"] == \
        later.isoformat()
    assert status["run_batches"] == 1
    assert status["run_purged"] == 2
    assert status["expired_pending"] == 1
    assert status["last_purge_at"] is None
    # Freshly started is in progress, not yet
    # interrupted; past the threshold it is.
    assert status["in_progress"] is True
    assert status["interrupted"] is False
    # A second purge cannot take over a record
    # with a fresh heartbeat or overwrite its
    # counters.
    assert store.purge_expired_signing_overlaps(
        db, now=later) == 0
    status = store.signing_overlap_purge_status(
        db, now=later)
    assert status["run_purged"] == 2
    assert status["expired_pending"] == 1
    stale = later + timedelta(
        seconds=store.SIGNING_PURGE_INTERRUPTED_SECONDS
        + 1)
    status = store.signing_overlap_purge_status(
        db, now=stale)
    assert status["interrupted"] is True
    assert status["in_progress"] is False
    # The hourly retry resumes, removes the rest,
    # and clears the partial record.
    assert monitor.retry_interrupted_signing_purge(
        db, now=stale) == 1
    status = store.signing_overlap_purge_status(
        db, now=stale)
    assert status["expired_pending"] == 0
    assert status["run_started_at"] is None
    assert status["run_retries"] == 0
    assert status["last_purge_at"] == stale.isoformat()
    # Completion count is cumulative across the
    # interrupted attempt and the retry.
    assert status["last_purge_count"] == 3
    assert status["interrupted"] is False
    # The interrupted attempt is not erased by
    # the eventual success.
    assert status["last_interrupted_at"] == \
        later.isoformat()
    assert status["last_interrupted_purged"] == 2
    # Nothing interrupted: the retry is a no-op.
    assert monitor.retry_interrupted_signing_purge(
        db, now=stale) == 0


def test_retry_bound_is_enforced(
        client, db, monkeypatch):
    later = _crash_after_first_batch(db, monkeypatch)
    # Every retry crashes the same way; the bound
    # stops the hourly loop instead of spinning.
    real = store._purge_expired_overlap

    def always_boom(conn, dataset_id, moment):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        signing_purge, "_purge_expired_overlap", always_boom)
    moment = later
    for attempt in range(
            store.SIGNING_PURGE_MAX_RETRIES):
        moment = moment + timedelta(hours=1)
        with pytest.raises(RuntimeError):
            monitor.retry_interrupted_signing_purge(
                db, now=moment)
        status = store.signing_overlap_purge_status(
            db, now=moment + timedelta(hours=1))
        assert status["run_retries"] == attempt + 1
    moment = moment + timedelta(hours=1)
    status = store.signing_overlap_purge_status(
        db, now=moment)
    assert status["interrupted"] is True
    assert status["retries_exhausted"] is True
    # Exhausted: no further attempt is made.
    assert monitor.retry_interrupted_signing_purge(
        db, now=moment) == 0
    status = store.signing_overlap_purge_status(
        db, now=moment)
    assert status["run_retries"] == \
        store.SIGNING_PURGE_MAX_RETRIES
    # A fresh daily run resets the bound and, once
    # the cause is fixed, completes.
    monkeypatch.setattr(
        signing_purge, "_purge_expired_overlap", real)
    assert store.purge_expired_signing_overlaps(
        db, now=moment) == 1
    status = store.signing_overlap_purge_status(
        db, now=moment)
    assert status["run_started_at"] is None
    assert status["run_retries"] == 0


def test_ops_page_interrupted_warning(
        client, db, monkeypatch):
    later = _crash_after_first_batch(db, monkeypatch)
    # Age the partial record past the threshold so
    # the page, reading real now, sees it as
    # interrupted with retries remaining.
    page = client.get("/admin/ops").get_data(
        as_text=True)
    assert "did not finish, so that run was " \
        "interrupted" in page
    assert "removed 2 expired secrets in 1 batch" \
        in page
    assert "retry automatically within the hour" \
        in page
    assert "0 of 3 hourly retries used" in page
    assert "whsec_" not in page
    # Exhaust the retries in the record: the page
    # switches to the manual resume guidance.
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE signing_overlap_purge_meta SET"
            " run_retries = ? WHERE id = 1",
            (store.SIGNING_PURGE_MAX_RETRIES,))
    page = client.get("/admin/ops").get_data(
        as_text=True)
    assert "Automatic hourly retries are used up" \
        in page
    assert "restart the app to resume" in page
    assert "signing_overlap_purge_error" in page
    # Scheduler wiring: the hourly block retries.
    import inspect
    import scheduler
    source = inspect.getsource(scheduler.start_scheduler)
    assert "retry_interrupted_signing_purge" in source
    assert later is not None
