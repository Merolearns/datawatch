"""Track KG: signing purge status split pins.

The overlap counts and purge status reads moved from
signing_purge.py into signing_purge_status.py;
signing_purge, signing, and store re-export every
moved name identically, and the leaf never imports
signing_purge.
"""

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import signing
import signing_purge
import signing_purge_status
import store
from app import create_app

MOVED = [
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
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-kg")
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
        assert getattr(signing_purge, name) is getattr(
            signing_purge_status, name)
        assert getattr(signing, name) is getattr(
            signing_purge_status, name)
        assert getattr(store, name) is getattr(
            signing_purge_status, name)
    assert signing_purge_status \
        .SIGNING_PURGE_STUCK_SECONDS == 36 * 3600


def test_leaf_imports_without_signing_purge():
    code = (
        "import sys; import signing_purge_status; "
        "assert 'signing_purge' not in sys.modules; "
        "assert 'signing' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_counts_and_status_round_trip(db):
    user = store.get_user(db, "owner")
    dataset_id = store.create_dataset(
        db, user["id"], "orders", CONTRACT)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_old", now=T0)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_new",
        overlap_seconds=3600, now=T0)
    assert signing_purge_status.signing_overlap_counts(
        db, now=T0) == {
            "active": 1, "expired_pending": 0}
    later = T0 + timedelta(seconds=3601)
    assert signing_purge_status.signing_overlap_counts(
        db, now=later) == {
            "active": 0, "expired_pending": 1}
    status = signing_purge_status \
        .signing_overlap_purge_status(db, now=later)
    assert status["expired_pending"] == 1
    assert status["stuck"] is True
    assert status["last_purge_at"] is None


def test_missing_table_round_trip(tmp_path):
    missing = str(tmp_path / "missing.db")
    assert signing_purge_status.signing_overlap_counts(
        missing, now=T0) is None
    assert signing_purge_status \
        .signing_overlap_purge_status(
            missing, now=T0) is None
