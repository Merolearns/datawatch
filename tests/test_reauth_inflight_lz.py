"""Track LZ: in-flight re-auth reads extracted to
reauth_inflight."""

import hashlib
import pickle
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import reauth
import reauth_inflight
import store

NAMES = [
    "ops_reauth_inflight",
    "ops_reauth_inflight_scope",
]

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def _ip_key(address):
    return hashlib.sha256(
        ("ops-ip:" + address).encode("utf-8")).hexdigest()


def _reserve(db, user_id, at, address):
    return store.record_ops_reauth_failure(
        db, user_id, now=at, ip_key=_ip_key(address),
        reserve=True)


def test_identity_across_leaf_reauth_and_store():
    assert len(NAMES) == 2
    for name in NAMES:
        leaf = getattr(reauth_inflight, name)
        assert getattr(reauth, name) is leaf, name
        assert getattr(store, name) is leaf, name


def test_leaf_imports_without_reauth_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import reauth_inflight; "
        "assert 'reauth' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_inflight_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    # Nothing in flight: no count, no age, no full scope.
    assert reauth_inflight.ops_reauth_inflight(db, now=NOW) == (0, None)
    assert reauth_inflight.ops_reauth_inflight_scope(
        db, 11, ip_key=_ip_key("203.0.113.9"), now=NOW) == ""
    row_id = _reserve(db, 11, NOW, "203.0.113.9")
    assert row_id is not None
    count, age = reauth.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=29))
    assert count == 1
    assert age == 29
    # The unheartbeated lease expires at thirty seconds.
    count, age = store.ops_reauth_inflight(
        db, now=NOW + timedelta(seconds=30))
    assert count == 0
    assert age is None


def test_inflight_scope_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    # One admin holds at most two checks in flight.
    for _ in range(store.OPS_REAUTH_INFLIGHT_ADMIN_LIMIT):
        assert _reserve(db, 11, NOW, "203.0.113.9") is not None
    assert reauth_inflight.ops_reauth_inflight_scope(
        db, 11, ip_key=_ip_key("203.0.113.9"), now=NOW) == "admin"
    # Another admin on a fresh address is under every cap.
    assert store.ops_reauth_inflight_scope(
        db, 12, ip_key=_ip_key("198.51.100.4"), now=NOW) == ""
    # Fill the address cap across admins and the scope names it.
    for user_id in (12, 13, 14):
        assert _reserve(db, user_id, NOW, "203.0.113.9") is not None
    assert reauth.ops_reauth_inflight_scope(
        db, 15, ip_key=_ip_key("203.0.113.9"), now=NOW) == "ip"
    # Fill the global cap across admins and addresses
    # and the scope names it for a fresh admin.
    for user_id, address in (
            (16, "198.51.100.4"), (16, "198.51.100.4"),
            (17, "198.51.100.5"), (17, "198.51.100.5"),
            (18, "198.51.100.6"), (18, "198.51.100.6"),
            (19, "198.51.100.7")):
        assert _reserve(db, user_id, NOW, address) is not None
    assert reauth_inflight.ops_reauth_inflight_scope(
        db, 20, ip_key=_ip_key("192.0.2.1"), now=NOW) == "global"


def test_pickle_resolves_to_leaf_function():
    for name in NAMES:
        fn = getattr(reauth, name)
        assert pickle.loads(pickle.dumps(fn)) is getattr(
            reauth_inflight, name), name
