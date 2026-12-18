"""Track IC: re-auth limiter core extracted to reauth_limiter."""

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dbconn
import reauth
import reauth_limiter
import store

NAMES = [
    "OPS_REAUTH_LIMIT",
    "OPS_REAUTH_IP_LIMIT",
    "OPS_REAUTH_GLOBAL_LIMIT",
    "OPS_REAUTH_WINDOW_SECONDS",
    "OPS_REAUTH_RESERVATION_LEASE_SECONDS",
    "OPS_REAUTH_INFLIGHT_ADMIN_LIMIT",
    "OPS_REAUTH_INFLIGHT_IP_LIMIT",
    "OPS_REAUTH_INFLIGHT_GLOBAL_LIMIT",
    "OPS_REAUTH_CYCLE_FREE_LIMIT",
    "OPS_REAUTH_RESERVATION_MAX_SECONDS",
    "_ensure_sighting_tables",
    "_purge_ops_reauth_rows",
    "_ops_reauth_moment",
    "ops_reauth_locked",
    "ops_reauth_failures_in_window",
    "ops_reauth_spray_locked",
]

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def test_identity_across_modules():
    assert len(NAMES) == 16
    for name in NAMES:
        assert getattr(reauth, name) is getattr(
            reauth_limiter, name), name
        assert getattr(store, name) is getattr(
            reauth_limiter, name), name
    assert reauth_limiter.OPS_REAUTH_LIMIT == 5
    assert reauth_limiter.OPS_REAUTH_IP_LIMIT == 15
    assert reauth_limiter.OPS_REAUTH_GLOBAL_LIMIT == 30
    assert reauth_limiter.OPS_REAUTH_WINDOW_SECONDS == 900
    assert reauth._connect is dbconn.connect
    assert reauth_limiter._connect is dbconn.connect


def test_leaf_imports_without_reauth():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import reauth_limiter; "
        "assert 'reauth' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_locked_round_trip_and_leaf_patch_bites(
        tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    uid = store.create_user(db, "ic-admin", "x")
    assert not reauth_limiter.ops_reauth_locked(
        db, uid, now=NOW)
    # The resident record path reads the limit through the
    # leaf, so patching the leaf governs both sides.
    monkeypatch.setattr(
        reauth_limiter, "OPS_REAUTH_LIMIT", 2)
    assert store.record_ops_reauth_failure(
        db, uid, now=NOW)
    assert store.record_ops_reauth_failure(
        db, uid, now=NOW)
    assert store.record_ops_reauth_failure(
        db, uid, now=NOW) is None
    assert reauth_limiter.ops_reauth_locked(db, uid, now=NOW)
    count, unlock = (
        reauth_limiter.ops_reauth_failures_in_window(
            db, uid, now=NOW))
    assert count == 2
    assert unlock.endswith("UTC")


def test_spray_and_purge_round_trip(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    monkeypatch.setattr(
        reauth_limiter, "OPS_REAUTH_IP_LIMIT", 3)
    for index in range(3):
        uid = store.create_user(db, f"ic-spray-{index}", "x")
        assert store.record_ops_reauth_failure(
            db, uid, now=NOW, ip_key="ic-ip")
    scope, unlock = reauth_limiter.ops_reauth_spray_locked(
        db, "ic-ip", now=NOW)
    assert scope == "ip"
    assert unlock.endswith("UTC")
    later = NOW + timedelta(
        seconds=reauth_limiter.OPS_REAUTH_WINDOW_SECONDS + 1)
    assert store.purge_ops_reauth_failures(db, now=later) >= 3
    scope, _unlock = reauth_limiter.ops_reauth_spray_locked(
        db, "ic-ip", now=later)
    assert scope == ""
