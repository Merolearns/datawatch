"""Track CA: limiter housekeeping.

Expired re-auth failure rows are purged on schedule,
reserved attempt slots expire after a short
lease unless confirmed as failures, and a successful
check clears only the admin scope while address and
global spray history stays counted.
"""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import monitor
import store

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _ip_key(address):
    return hashlib.sha256(
        ("ops-ip:" + address).encode("utf-8")).hexdigest()


def _count(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM ops_reauth_failures"
        ).fetchone()[0]


def test_scheduler_purge_deletes_expired_rows(tmp_path):
    db = str(tmp_path / "test.db")
    # Record newest first: recording also purges
    # opportunistically, and this test is about the
    # scheduled purge finding rows that lingered.
    store.record_ops_reauth_failure(
        db, 13, now=NOW, ip_key=_ip_key("203.0.113.9"))
    old = NOW - timedelta(minutes=16)
    for user_id in (11, 12):
        store.record_ops_reauth_failure(
            db, user_id, now=old, ip_key=_ip_key("203.0.113.9"))
    # A stale reservation from two minutes ago is past
    # its lease even though it is inside the window.
    store.record_ops_reauth_failure(
        db, 14, now=NOW - timedelta(minutes=2),
        ip_key=_ip_key("198.51.100.4"), reserve=True)
    assert _count(db) == 4
    purged = monitor.purge_ops_reauth_failures(db, now=NOW)
    assert purged == 3
    # The stale reservation settles as cycle history
    # (track CC) instead of deleting outright, so the
    # fresh failure and the cycle row remain.
    assert _count(db) == 2
    # Second run is a no-op.
    assert monitor.purge_ops_reauth_failures(
        db, now=NOW) == 0
    assert _count(db) == 2


def test_reservation_lease_boundary(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    # Fill the address in-flight cap with reservations
    # (track CE): they hold slots while the lease
    # runs, so a parallel burst cannot guess past the
    # in-flight cap, but they never spray-lock the
    # address the way confirmed failures do.
    for user_id in range(
            20, 20 + store.OPS_REAUTH_INFLIGHT_IP_LIMIT):
        assert store.record_ops_reauth_failure(
            db, user_id, now=NOW, ip_key=key,
            reserve=True) is not None
    assert store.record_ops_reauth_failure(
        db, 99, now=NOW, ip_key=key,
        reserve=True) is None
    scope, _unlock = store.ops_reauth_spray_locked(
        db, key, now=NOW + timedelta(seconds=29))
    assert scope == ""
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=29))
    assert count == store.OPS_REAUTH_INFLIGHT_IP_LIMIT
    # At the lease boundary the unconfirmed reservations
    # expire: a crash mid-check does not hold the
    # address for the full fifteen minutes.
    scope, _unlock = store.ops_reauth_spray_locked(
        db, key, now=NOW + timedelta(seconds=30))
    assert scope == ""
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=30))
    assert count == 0
    # Expired reservations stay as cycle history
    # (track CC) but count toward no cap: each admin
    # used one free expiry and is not locked.
    assert _count(db) == store.OPS_REAUTH_INFLIGHT_IP_LIMIT
    assert not store.ops_reauth_locked(
        db, 20, now=NOW + timedelta(seconds=30))


def test_confirmed_reservation_counts_full_window(tmp_path):
    db = str(tmp_path / "test.db")
    row_id = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=_ip_key("203.0.113.9"),
        reserve=True)
    store.confirm_ops_reauth_failure(db, row_id)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(minutes=5))
    assert count == 1
    # Release after confirmation must not delete the
    # recorded failure.
    store.release_ops_reauth_attempt(db, row_id)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(minutes=5))
    assert count == 1


def test_success_clears_admin_scope_only(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    # One admin reaches the per-admin limit from one
    # address; two other admins add spray history.
    for _ in range(store.OPS_REAUTH_LIMIT):
        store.record_ops_reauth_failure(
            db, 11, now=NOW, ip_key=key)
    for user_id in (12, 13):
        for _ in range(store.OPS_REAUTH_LIMIT):
            store.record_ops_reauth_failure(
                db, user_id, now=NOW, ip_key=key)
    assert store.ops_reauth_locked(db, 11, now=NOW)
    scope, _unlock = store.ops_reauth_spray_locked(
        db, key, now=NOW)
    assert scope == "ip"
    # A successful check clears the admin scope, so the
    # admin can try again, but the address history is
    # not washed out: the spray cap still holds.
    store.reset_ops_reauth_failures(db, 11)
    assert not store.ops_reauth_locked(db, 11, now=NOW)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW)
    assert count == 0
    scope, _unlock = store.ops_reauth_spray_locked(
        db, key, now=NOW)
    assert scope == "ip"
    # New failures for the cleared admin record again
    # from a clean address and count toward the admin
    # scope once more.
    other = _ip_key("198.51.100.4")
    assert store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=other) is not None
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW)
    assert count == 1


def test_slow_failure_survives_lease_purge(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    row_id = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key, reserve=True)
    # Verification crawls past the lease and the row is
    # purged before the failure is confirmed.
    assert store.purge_ops_reauth_failures(
        db, now=NOW + timedelta(seconds=61)) == 1
    store.confirm_ops_reauth_failure(
        db, row_id, user_id=11, ip_key=key,
        now=NOW + timedelta(seconds=61))
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(minutes=5))
    assert count == 1


def test_success_does_not_clear_concurrent_failure(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key)
    reserved = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key, reserve=True)
    # A guess confirmed while the successful check was
    # verifying lands after the reservation.
    concurrent = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key, reserve=True)
    store.confirm_ops_reauth_failure(
        db, concurrent, user_id=11, ip_key=key, now=NOW)
    store.release_ops_reauth_attempt(db, reserved)
    store.reset_ops_reauth_failures(
        db, 11, before_row_id=reserved)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW)
    assert count == 1
