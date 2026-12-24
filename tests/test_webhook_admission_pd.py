"""Track PD pins: webhook admission leaf (webhook_admission.py).

_webhook_admit moved verbatim from webhook_guards.py into the
leaf; webhook_guards re-exports it, so the monitor and
webhook_delivery chains keep the identical function object,
and the shared guard lock and hit counters stay the same
objects across the leaf, webhook_guards, and webhook_hourly.
"""

import pickle
import subprocess
import sys

import monitor
import webhook_admission
import webhook_delivery
import webhook_guards
import webhook_hourly


def test_admit_identity_across_chain():
    assert webhook_guards._webhook_admit is webhook_admission._webhook_admit
    assert monitor._webhook_admit is webhook_admission._webhook_admit
    assert webhook_delivery._webhook_admit is webhook_admission._webhook_admit


def test_shared_state_identity():
    assert webhook_admission._webhook_guard_lock is (
        webhook_hourly._webhook_guard_lock)
    assert webhook_admission._webhook_guard_lock is (
        webhook_guards._webhook_guard_lock)
    assert webhook_admission._webhook_hits is webhook_hourly._webhook_hits
    assert webhook_admission._webhook_hits is webhook_guards._webhook_hits
    assert webhook_admission._webhook_global_hits is (
        webhook_hourly._webhook_global_hits)
    assert webhook_admission._webhook_host_hits is (
        webhook_hourly._webhook_host_hits)
    assert webhook_admission._webhook_pending_backfill is (
        webhook_hourly._webhook_pending_backfill)


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys, webhook_admission;"
        "assert 'webhook_guards' not in sys.modules;"
        "assert 'monitor' not in sys.modules;"
        "print('ok')")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_pickle_leaf_and_old_paths():
    assert webhook_admission._webhook_admit.__module__ == (
        "webhook_admission")
    blob = pickle.dumps(webhook_admission._webhook_admit)
    assert pickle.loads(blob) is webhook_admission._webhook_admit
    old = b"cwebhook_guards\n_webhook_admit\n."
    assert pickle.loads(old) is webhook_admission._webhook_admit
    old_monitor = b"cmonitor\n_webhook_admit\n."
    assert pickle.loads(old_monitor) is webhook_admission._webhook_admit


def test_admit_round_trip_records_shared_hits(tmp_path):
    db_path = str(tmp_path / "guard.db")
    webhook_guards._reset_webhook_guards()
    try:
        stop, _claim = webhook_admission._webhook_admit(
            db_path, 7, url="https://EXAMPLE.com./hook")
        assert stop is None
        key = (db_path, 7)
        assert len(webhook_guards._webhook_hits[key]) == 1
        assert len(webhook_admission._webhook_hits[key]) == 1
        host_key = (db_path, "example.com")
        assert len(webhook_hourly._webhook_host_hits[host_key]) == 1
        stop, _claim = webhook_guards._webhook_admit(db_path, 7)
        assert stop is None
        assert len(webhook_admission._webhook_hits[key]) == 2
    finally:
        webhook_guards._reset_webhook_guards()
    assert webhook_admission._webhook_hits == {}


def test_reset_stays_resident_and_clears_leaf_state(tmp_path):
    assert webhook_guards._reset_webhook_guards.__module__ == (
        "webhook_guards")
    db_path = str(tmp_path / "guard2.db")
    webhook_guards._reset_webhook_guards()
    webhook_admission._webhook_admit(db_path, 3)
    assert webhook_admission._webhook_hits
    webhook_guards._reset_webhook_guards()
    assert webhook_admission._webhook_hits == {}
    assert webhook_admission._webhook_global_hits == {}
    assert webhook_admission._webhook_host_hits == {}
