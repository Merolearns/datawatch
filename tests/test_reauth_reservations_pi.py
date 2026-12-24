"""Track PI pins: the reservation lifecycle (record,
heartbeat, release) lives in reauth_reservations, and
reauth and store re-export the identical objects.
Behavior is unchanged: reservations hold in-flight slots
without counting as failures, heartbeats extend the
lease inside its bound, and release frees the slot."""

import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import reauth
import reauth_limiter
import reauth_reservations
import store

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
NAMES = (
    "record_ops_reauth_failure",
    "heartbeat_ops_reauth_reservation",
    "release_ops_reauth_attempt",
)


def test_identity_across_leaf_reauth_store():
    for name in NAMES:
        leaf = getattr(reauth_reservations, name)
        assert getattr(reauth, name) is leaf
        assert getattr(store, name) is leaf


def test_leaf_isolation_fresh_interpreter():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys\n"
        "import reauth_reservations\n"
        "assert 'reauth' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in NAMES:
        fn = getattr(reauth_reservations, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reauth():
    for name in NAMES:
        fn = getattr(reauth_reservations, name)
        original = fn.__module__
        try:
            fn.__module__ = "reauth"
            raw = pickle.dumps(fn)
        finally:
            fn.__module__ = original
        assert pickle.loads(raw) is fn


def test_recorded_failures_lock_at_the_limit(tmp_path):
    db = str(tmp_path / "reauth.db")
    for _ in range(reauth_limiter.OPS_REAUTH_LIMIT):
        row_id = reauth_reservations.record_ops_reauth_failure(
            db, 7, now=NOW, ip_key="host-a")
        assert row_id
    assert reauth_limiter.ops_reauth_locked(db, 7, now=NOW)
    # Failures past the limit are not recorded, so retrying
    # while locked never extends the wait.
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, ip_key="host-a") is None
    count, _unlock = reauth_limiter.ops_reauth_failures_in_window(
        db, 7, now=NOW)
    assert count == reauth_limiter.OPS_REAUTH_LIMIT


def test_reservation_holds_slot_without_counting_as_failure(
        tmp_path):
    db = str(tmp_path / "reauth.db")
    row_id = reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, ip_key="host-a", reserve=True)
    assert row_id
    assert not reauth_limiter.ops_reauth_locked(db, 7, now=NOW)
    count, _unlock = reauth_limiter.ops_reauth_failures_in_window(
        db, 7, now=NOW)
    assert count == 0
    inflight, _age = reauth.ops_reauth_inflight(db, now=NOW)
    assert inflight == 1


def test_inflight_cap_refuses_extra_reservations(tmp_path):
    db = str(tmp_path / "reauth.db")
    limit = reauth_limiter.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
    for _ in range(limit):
        assert reauth_reservations.record_ops_reauth_failure(
            db, 7, now=NOW, reserve=True)
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, reserve=True) is None


def test_heartbeat_extends_live_reservation_only(tmp_path):
    db = str(tmp_path / "reauth.db")
    row_id = reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, reserve=True)
    later = NOW + timedelta(seconds=20)
    assert reauth_reservations.heartbeat_ops_reauth_reservation(
        db, row_id, now=later) is True
    # The lease is bounded: long past the maximum total the
    # reservation is never resurrected.
    much_later = NOW + timedelta(
        seconds=reauth_limiter.OPS_REAUTH_RESERVATION_MAX_SECONDS
        + 60)
    assert reauth_reservations.heartbeat_ops_reauth_reservation(
        db, row_id, now=much_later) is False
    assert reauth_reservations.heartbeat_ops_reauth_reservation(
        db, None, now=NOW) is False
    assert reauth_reservations.heartbeat_ops_reauth_reservation(
        db, 0, now=NOW) is False


def test_release_frees_the_slot(tmp_path):
    db = str(tmp_path / "reauth.db")
    limit = reauth_limiter.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT
    rows = [
        reauth_reservations.record_ops_reauth_failure(
            db, 7, now=NOW, reserve=True)
        for _ in range(limit)
    ]
    assert all(rows)
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, reserve=True) is None
    reauth_reservations.release_ops_reauth_attempt(db, rows[0])
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW, reserve=True)
    # Releasing nothing is a quiet no-op.
    assert reauth_reservations.release_ops_reauth_attempt(
        db, None) is None
    assert reauth_reservations.release_ops_reauth_attempt(
        db, 0) is None


def test_moved_bodies_resolve_only_the_limiter_module():
    # Globals audit: the only global any moved body loads
    # is the reauth_limiter module object itself, and it
    # is the identical object reauth imports. No shared
    # mutable state lives in either module (all limiter
    # state is rows in the database), so no state object
    # could be duplicated by the move.
    import dis

    for name in NAMES:
        fn = getattr(reauth_reservations, name)
        loaded = {
            instruction.argval
            for instruction in dis.get_instructions(fn)
            if instruction.opname == "LOAD_GLOBAL"
        }
        assert loaded == {"reauth_limiter"}
        assert fn.__globals__["reauth_limiter"] is reauth_limiter
        assert reauth.__dict__["reauth_limiter"] is reauth_limiter


def test_limiter_constants_govern_through_module_object(
        tmp_path, monkeypatch):
    # The leaf resolves caps through the reauth_limiter
    # module object at call time, so patching the limiter
    # governs the moved code exactly as before the split.
    db = str(tmp_path / "reauth.db")
    monkeypatch.setattr(reauth_limiter, "OPS_REAUTH_LIMIT", 1)
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW)
    assert reauth_reservations.record_ops_reauth_failure(
        db, 7, now=NOW) is None
    assert reauth_limiter.ops_reauth_locked(db, 7, now=NOW)
