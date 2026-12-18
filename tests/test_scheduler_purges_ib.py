"""Track IB: housekeeping purges extracted from scheduler.

The five scheduled purge helpers live in scheduler_purges;
scheduler and monitor re-export them identically, and the
scheduler loop keeps calling the same objects. Patch
scheduler_purges.<name> for the implementations.
"""

import hashlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

import monitor
import scheduler
import scheduler_purges
import store

NAMES = (
    "purge_support_drafts",
    "purge_expired_signing_overlaps",
    "retry_interrupted_signing_purge",
    "purge_ops_reauth_failures",
    "purge_previous_secret_sightings",
)


def test_purges_reexport_identically():
    for name in NAMES:
        leaf = getattr(scheduler_purges, name)
        assert getattr(scheduler, name) is leaf, name
        assert getattr(monitor, name) is leaf, name
    assert scheduler_purges.logger.name == "monitor"


def test_leaf_imports_without_scheduler_or_monitor():
    code = (
        "import sys; import scheduler_purges; "
        "assert 'scheduler' not in sys.modules; "
        "assert 'monitor' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def test_purges_round_trip_on_empty_database(db):
    assert scheduler_purges.purge_support_drafts(db) == 0
    assert scheduler_purges.purge_expired_signing_overlaps(
        db) == 0
    assert scheduler_purges.retry_interrupted_signing_purge(
        db) == 0
    assert scheduler_purges.purge_ops_reauth_failures(db) == 0
    assert scheduler_purges.purge_previous_secret_sightings(
        db, environ={}) == 0


def test_reauth_purge_deletes_expired_rows(db):
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    ip_key = hashlib.sha256(
        b"ops-ip:203.0.113.9").hexdigest()
    store.record_ops_reauth_failure(
        db, 11, now=now - timedelta(minutes=20),
        ip_key=ip_key)
    assert monitor.purge_ops_reauth_failures(
        db, now=now) == 1
    assert monitor.purge_ops_reauth_failures(
        db, now=now) == 0




@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "ib.db")
    store.init_db(path)
    return path
