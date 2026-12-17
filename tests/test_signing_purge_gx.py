"""Track GX: signing purge split pins.

The overlap purge machinery moved from signing.py into
signing_purge.py; signing and store re-export every moved
name identically, and the leaf never imports signing.
"""

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import signing
import signing_purge
import store
from app import create_app

MOVED = [
    "_signing_moment",
    "_ensure_signing_columns",
    "_purge_expired_overlap",
    "_ensure_signing_purge_meta",
    "_record_signing_purge_start",
    "_record_signing_purge_progress",
    "_record_signing_purge_run",
    "SIGNING_PURGE_BATCH",
    "SIGNING_PURGE_INTERRUPTED_SECONDS",
    "SIGNING_PURGE_MAX_RETRIES",
    "purge_expired_signing_overlaps",
    "signing_overlap_counts",
    "SIGNING_PURGE_STUCK_SECONDS",
    "signing_overlap_purge_status",
]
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
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-gx")
    yield


@pytest.fixture
def db(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    client = app.test_client()
    client.post("/register", data={
        "username": "owner",
        "password": "password123"})
    return app.config["DB_PATH"]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(signing, name) is getattr(
            signing_purge, name)
        assert getattr(store, name) is getattr(
            signing_purge, name)
    assert signing_purge.SIGNING_PURGE_BATCH == 100
    assert signing_purge.SIGNING_PURGE_MAX_RETRIES == 3
    assert signing_purge.SIGNING_PURGE_STUCK_SECONDS \
        == 36 * 3600


def test_leaf_imports_without_signing_or_store():
    code = (
        "import sys; import signing_purge; "
        "assert 'signing' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_purge_round_trip(db):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_old", now=T0)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_new",
        overlap_seconds=3600, now=T0)
    later = T0 + timedelta(seconds=3601)
    assert signing_purge.signing_overlap_counts(
        db, now=later) == {
            "active": 0, "expired_pending": 1}
    assert signing_purge.purge_expired_signing_overlaps(
        db, now=later) == 1
    assert signing_purge.purge_expired_signing_overlaps(
        db, now=later) == 0
    status = signing_purge.signing_overlap_purge_status(
        db, now=later)
    assert status["expired_pending"] == 0
    assert status["last_purge_count"] == 0


def test_missing_table_round_trip(tmp_path):
    missing = str(tmp_path / "missing.db")
    assert signing_purge.signing_overlap_counts(
        missing, now=T0) is None
    assert signing_purge.signing_overlap_purge_status(
        missing, now=T0) is None
    assert signing_purge.purge_expired_signing_overlaps(
        missing, now=T0) == 0
    assert signing_purge._signing_moment(
        "2026-12-15T00:00:00+00:00") == T0
