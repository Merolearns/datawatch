"""Track CC: reservation cycle guard.

Repeated expired step-up reservations count toward the
admin cap past a free threshold, a heartbeat extends a
live reservation lease within a bounded total while
verification runs, and limiter housekeeping runs hourly
instead of daily.
"""

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import monitor
import store

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _ip_key(address):
    return hashlib.sha256(
        ("ops-ip:" + address).encode("utf-8")).hexdigest()


def _expire_one(db, user_id, at, key):
    row_id = store.record_ops_reauth_failure(
        db, user_id, now=at, ip_key=key, reserve=True)
    assert row_id is not None
    store.purge_ops_reauth_failures(
        db, now=at + timedelta(seconds=61))
    return at + timedelta(seconds=61)


def test_expired_reservation_cycles_hit_admin_cap(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    # The free threshold absorbs crash-like expiries:
    # none of them count toward the admin cap.
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 11, at, key)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at)
    assert count == 0
    assert not store.ops_reauth_locked(db, 11, now=at)
    # Every further expiry in the window converts into
    # an admin-cap failure, so cycling reservations
    # cannot hold step-up checks blocked forever.
    for expected in range(1, store.OPS_REAUTH_LIMIT + 1):
        at = _expire_one(db, 11, at, key)
        count, _unlock = \
            store.ops_reauth_failures_in_window(
                db, 11, now=at)
        assert count == expected
    assert store.ops_reauth_locked(db, 11, now=at)
    # A new reservation is refused while locked, and
    # converted cycle failures never count toward the
    # address or global spray caps.
    assert store.record_ops_reauth_failure(
        db, 11, now=at, ip_key=key, reserve=True) is None
    scope, _unlock = store.ops_reauth_spray_locked(
        db, key, now=at)
    assert scope == ""


def test_converted_cycle_stamped_at_expiry(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 11, at, key)
    # Reserve once more, then purge long after the
    # lease expired: the converted failure is stamped
    # at lease expiry, so the late purge does not
    # stretch the fifteen-minute window.
    assert store.record_ops_reauth_failure(
        db, 11, now=at, ip_key=key, reserve=True)
    store.purge_ops_reauth_failures(
        db, now=at + timedelta(minutes=10))
    count, unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at + timedelta(minutes=10))
    assert count == 1
    expected = (at + timedelta(
        seconds=store.OPS_REAUTH_RESERVATION_LEASE_SECONDS
        + 900)).strftime(
        "%H:%M UTC")
    assert unlock == expected


def test_success_clears_cycle_history(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT + 1):
        at = _expire_one(db, 11, at, key)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at)
    assert count == 1
    # A successful check proves the admin and restores
    # the free expiry threshold.
    store.reset_ops_reauth_failures(db, 11)
    at = _expire_one(db, 11, at, key)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at)
    assert count == 0


def test_heartbeat_extends_lease_within_bound(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    row_id = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key, reserve=True)
    # Heartbeats keep the slot alive past the original
    # thirty-second lease while verification runs, but
    # expiry is capped at the maximum total from the
    # original reservation, however late a stamp lands.
    for offset in (20, 45, 70, 95, 120):
        assert store.heartbeat_ops_reauth_reservation(
            db, row_id,
            now=NOW + timedelta(seconds=offset))
    # Still in flight, and in-flight checks are not
    # failures (track CE).
    count, _age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=149))
    assert count == 1
    failures, _unlock = \
        store.ops_reauth_failures_in_window(
            db, 11, now=NOW + timedelta(seconds=149))
    assert failures == 0
    assert not store.heartbeat_ops_reauth_reservation(
        db, row_id,
        now=NOW + timedelta(
            seconds=store.OPS_REAUTH_RESERVATION_MAX_SECONDS))
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(seconds=151))
    assert count == 0


def test_max_lease_cycling_still_locks(tmp_path):
    # Adversarial review (track CC): cycling at maximum
    # lease length must still accumulate converted
    # failures to the admin cap inside one window, not
    # stabilize below it with the slot always occupied.
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    locked = False
    for _cycle in range(12):
        row_id = store.record_ops_reauth_failure(
            db, 11, now=at, ip_key=key, reserve=True)
        if row_id is None:
            locked = True
            break
        # Hold the slot to the heartbeat bound, then let
        # it expire unconfirmed.
        for offset in (20, 45, 70, 95, 120):
            assert store.heartbeat_ops_reauth_reservation(
                db, row_id,
                now=at + timedelta(seconds=offset))
        at = at + timedelta(
            seconds=store.OPS_REAUTH_RESERVATION_MAX_SECONDS
            + 1)
        store.purge_ops_reauth_failures(db, now=at)
        if store.ops_reauth_locked(db, 11, now=at):
            locked = True
            break
    assert locked


def test_confirm_after_conversion_counts_once(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 11, at, key)
    row_id = store.record_ops_reauth_failure(
        db, 11, now=at, ip_key=key, reserve=True)
    # The reservation expires and settles as a converted
    # failure before the slow check confirms: confirming
    # supersedes that row instead of adding a second.
    store.purge_ops_reauth_failures(
        db, now=at + timedelta(seconds=61))
    store.confirm_ops_reauth_failure(
        db, row_id, user_id=11, ip_key=key,
        now=at + timedelta(seconds=61))
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at + timedelta(seconds=61))
    assert count == 1


def test_late_success_clears_own_converted_row(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    at = NOW
    for _ in range(store.OPS_REAUTH_CYCLE_FREE_LIMIT):
        at = _expire_one(db, 11, at, key)
    row_id = store.record_ops_reauth_failure(
        db, 11, now=at, ip_key=key, reserve=True)
    # Verification outlives the lease, the row settles
    # as a converted failure, then the password proves
    # correct: the success clears its own converted row.
    store.purge_ops_reauth_failures(
        db, now=at + timedelta(seconds=61))
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at + timedelta(seconds=61))
    assert count == 1
    store.release_ops_reauth_attempt(db, row_id)
    store.reset_ops_reauth_failures(
        db, 11, before_row_id=row_id)
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=at + timedelta(seconds=61))
    assert count == 0


def test_heartbeat_never_resurrects_expired(tmp_path):
    db = str(tmp_path / "test.db")
    key = _ip_key("203.0.113.9")
    row_id = store.record_ops_reauth_failure(
        db, 11, now=NOW, ip_key=key, reserve=True)
    # At and past the lease boundary the reservation is
    # expired; a late heartbeat cannot revive it.
    assert not store.heartbeat_ops_reauth_reservation(
        db, row_id, now=NOW + timedelta(seconds=30))
    assert not store.heartbeat_ops_reauth_reservation(
        db, row_id, now=NOW + timedelta(seconds=31))
    count, _unlock = store.ops_reauth_failures_in_window(
        db, 11, now=NOW + timedelta(seconds=61))
    assert count == 0


def test_limiter_purge_runs_hourly(tmp_path):
    # The scheduler settles limiter rows in its hourly
    # block, not the daily one, so an idle system does
    # not keep expired rows for up to a day.
    source = (Path(monitor.__file__).parent
              / "scheduler.py").read_text(
        encoding="utf-8")
    hourly = source.split("if last_alert_hour[0] != hour:")[1]
    assert "purge_ops_reauth_failures(db_path)" in hourly
    daily = source.split("if last_purge_day[0] != today:")[1]
    daily = daily.split("if last_alert_hour[0] != hour:")[0]
    assert "purge_ops_reauth_failures" not in daily
    # And the hourly job itself settles rows that
    # expired while the system sat idle.
    db = str(tmp_path / "test.db")
    store.record_ops_reauth_failure(
        db, 11, now=NOW - timedelta(minutes=20),
        ip_key=_ip_key("203.0.113.9"))
    assert monitor.purge_ops_reauth_failures(
        db, now=NOW) == 1


def test_lockout_wording_names_interrupted_checks():
    # Operator review (track CC): a lockout reached by
    # interrupted checks must not read as unexplained
    # password failures.
    import admin_ops_reauth_responses

    source = Path(admin_ops_reauth_responses.__file__).read_text(
        encoding="utf-8")
    assert "failed or interrupted password" in source
    assert "counts as" in source
    assert "interrupted after a small allowance" in source
