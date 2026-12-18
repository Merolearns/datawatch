"""Track IH: signing purge meta split pins.

The purge run record, its constants, and the shared
_signing_moment helper moved from signing_purge.py into
signing_purge_meta.py; signing_purge, signing, and store
re-export every moved name identically, and the leaf
never imports signing_purge.
"""

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import dbconn
import signing
import signing_purge
import signing_purge_meta
import store
from app import create_app

MOVED = [
    "_signing_moment",
    "_ensure_signing_purge_meta",
    "_record_signing_purge_start",
    "_record_signing_purge_progress",
    "_record_signing_purge_run",
    "SIGNING_PURGE_BATCH",
    "SIGNING_PURGE_INTERRUPTED_SECONDS",
    "SIGNING_PURGE_MAX_RETRIES",
]
T0 = datetime(2026, 12, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-ih")
    yield


@pytest.fixture
def db(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app.config["DB_PATH"]


def test_moved_names_identical_across_modules():
    for name in MOVED:
        assert getattr(signing_purge, name) is getattr(
            signing_purge_meta, name)
        assert getattr(signing, name) is getattr(
            signing_purge_meta, name)
        assert getattr(store, name) is getattr(
            signing_purge_meta, name)
    assert signing_purge_meta.SIGNING_PURGE_BATCH == 100
    assert signing_purge_meta \
        .SIGNING_PURGE_INTERRUPTED_SECONDS == 600
    assert signing_purge_meta.SIGNING_PURGE_MAX_RETRIES \
        == 3


def test_leaf_imports_without_signing_purge_or_store():
    code = (
        "import sys; import signing_purge_meta; "
        "assert 'signing_purge' not in sys.modules; "
        "assert 'signing' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_record_round_trip(db):
    with dbconn.connect(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        claim = signing_purge_meta \
            ._record_signing_purge_start(conn, T0, False)
        assert claim is not None
        token, base_batches, base_purged = claim
        assert (base_batches, base_purged) == (0, 0)
        # A fresh heartbeat owns the record: a second
        # claim at the same moment refuses.
        assert signing_purge_meta \
            ._record_signing_purge_start(
                conn, T0, False) is None
        with pytest.raises(RuntimeError):
            signing_purge_meta \
                ._record_signing_purge_progress(
                    conn, "wrong-token", 1, 1, T0)
        signing_purge_meta \
            ._record_signing_purge_progress(
                conn, token, 1, 7, T0)
        signing_purge_meta._record_signing_purge_run(
            conn, T0, 7, token)
    status = signing_purge.signing_overlap_purge_status(
        db, now=T0)
    assert status["last_purge_count"] == 7
    assert status["in_progress"] is False
    assert status["interrupted"] is False


def test_retry_claim_and_moment_round_trip(db):
    assert signing_purge_meta._signing_moment(
        "2026-12-15T00:00:00+00:00") == T0
    assert signing_purge_meta._signing_moment(
        datetime(2026, 12, 15)) == T0
    with dbconn.connect(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        claim = signing_purge_meta \
            ._record_signing_purge_start(conn, T0, False)
        token, _, _ = claim
        signing_purge_meta \
            ._record_signing_purge_progress(
                conn, token, 2, 5, T0)
    later = T0 + timedelta(
        seconds=signing_purge_meta
        .SIGNING_PURGE_INTERRUPTED_SECONDS + 1)
    with dbconn.connect(db) as conn:
        conn.execute("BEGIN IMMEDIATE")
        retry = signing_purge_meta \
            ._record_signing_purge_start(conn, later, True)
        assert retry is not None
        _, base_batches, base_purged = retry
        # Cumulative counters survive the retry claim.
        assert (base_batches, base_purged) == (2, 5)
    status = signing_purge.signing_overlap_purge_status(
        db, now=later)
    assert status["run_retries"] == 1
    assert status["run_purged"] == 5
    assert status["in_progress"] is True
