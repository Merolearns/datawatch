"""Track DJ: ops purge visibility.

The daily overlap purge now persists its last run
time and count, the ops page shows the oldest
expired age beside them, and expired secrets
waiting past 36 hours without a purge raise a
stuck-scheduler warning instead of looking like a
quiet day.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import monitor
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
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-dj")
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


def _dataset(db, name):
    user = store.get_user(db, "owner")
    return store.create_dataset(
        db, user["id"], name, CONTRACT)


def _overlap(db, dataset_id, overlap_seconds, now=T0):
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_old_" + str(dataset_id),
        now=now)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_new_" + str(dataset_id),
        overlap_seconds=overlap_seconds, now=now)


def test_last_purge_persisted_even_when_quiet(client, db):
    expired = _dataset(db, "expired")
    _overlap(db, expired, 3600)
    later = T0 + timedelta(seconds=3601)
    status = store.signing_overlap_purge_status(
        db, now=later)
    assert status["expired_pending"] == 1
    assert status["oldest_expired_age_seconds"] == 1
    assert status["last_purge_at"] is None
    assert status["stuck"] is True
    assert monitor.purge_expired_signing_overlaps(
        db, now=later) == 1
    status = store.signing_overlap_purge_status(
        db, now=later)
    assert status["expired_pending"] == 0
    assert status["last_purge_at"] == \
        later.isoformat()
    assert status["last_purge_count"] == 1
    assert status["stuck"] is False
    # A quiet run still records its time and a zero
    # count, so silence means the scheduler stopped.
    quiet = later + timedelta(days=1)
    assert monitor.purge_expired_signing_overlaps(
        db, now=quiet) == 0
    status = store.signing_overlap_purge_status(
        db, now=quiet)
    assert status["last_purge_at"] == quiet.isoformat()
    assert status["last_purge_count"] == 0


def test_stuck_threshold_is_over_36_hours(client, db):
    expired = _dataset(db, "expired")
    _overlap(db, expired, 3600)
    # Record a purge before the overlap expires.
    assert store.purge_expired_signing_overlaps(
        db, now=T0) == 0
    at_limit = T0 + timedelta(hours=36)
    status = store.signing_overlap_purge_status(
        db, now=at_limit)
    assert status["expired_pending"] == 1
    assert status["oldest_expired_age_seconds"] == \
        35 * 3600
    assert status["last_purge_age_seconds"] == \
        36 * 3600
    assert status["stuck"] is False
    past = at_limit + timedelta(seconds=1)
    status = store.signing_overlap_purge_status(
        db, now=past)
    assert status["stuck"] is True
    # An expired secret older than the last completed
    # purge is stuck at once, not after 36 hours:
    # that run should have removed it.
    assert store.purge_expired_signing_overlaps(
        db, now=past) == 1
    missed = _dataset(db, "missed")
    _overlap(db, missed, 3600, now=past)
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE webhook_signing_secrets SET"
            " overlap_until = ? WHERE dataset_id = ?",
            ((past - timedelta(hours=2)).isoformat(),
             missed))
    status = store.signing_overlap_purge_status(
        db, now=past)
    assert status["expired_pending"] == 1
    assert status["missed_by_purge"] is True
    assert status["stuck"] is True
    # No expired secrets waiting: never stuck, however
    # old the last run is.
    assert store.purge_expired_signing_overlaps(
        db, now=past) == 1
    status = store.signing_overlap_purge_status(
        db, now=past + timedelta(days=30))
    assert status["expired_pending"] == 0
    assert status["stuck"] is False
    # Heartbeat staleness is visible on its own, so
    # a dead scheduler shows before anything expires.
    assert status["heartbeat_stale"] is True
    # A previous secret with no overlap end is an
    # anomaly, never silently uncounted.
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE webhook_signing_secrets SET"
            " previous_secret_enc = 'x',"
            " overlap_until = NULL"
            " WHERE dataset_id = ?", (missed,))
    status = store.signing_overlap_purge_status(
        db, now=past)
    assert status["no_expiry"] == 1
    assert status["active"] == 0
    assert status["expired_pending"] == 0


def test_ops_page_purge_visibility(client, db):
    expired = _dataset(db, "expired")
    _overlap(db, expired, 3600)
    # The page reads real now, long past the fixed
    # test window, with no purge recorded: the
    # warning and the audit wording are the pins.
    page = client.get("/admin/ops").get_data(
        as_text=True)
    assert "expired awaiting the daily purge" in page
    assert "(oldest expired " in page
    assert "Webhook signing overlap purge: " \
        "no run recorded yet" in page
    assert "Warning: expired signing secrets are " \
        "waiting" in page
    assert "scheduler may be stuck" in page
    assert "webhook_signing_overlap_expired" in page
    assert "account export" in page
    assert "whsec_" not in page
    # After a purge at real now the page shows the
    # run and drops the warning.
    assert monitor.purge_expired_signing_overlaps(
        db) == 1
    page = client.get("/admin/ops").get_data(
        as_text=True)
    assert "Webhook signing overlap purge: " \
        "last completed " in page
    assert "removed 1 expired secret." in page
    assert "scheduler may be stuck" not in page
    assert "No action needed." in page


def test_status_before_signing_table(client, db):
    with store._connect(db) as conn:
        conn.execute(
            "DROP TABLE webhook_signing_secrets")
    assert store.signing_overlap_purge_status(db) is None
    # No run is recorded against a missing table, so
    # the unavailable counts are never masked.
    assert store.purge_expired_signing_overlaps(db) == 0
    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "SELECT COUNT(*) FROM"
            " signing_overlap_purge_meta").fetchone()
    assert rows[0] == 0
