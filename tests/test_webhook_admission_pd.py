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


# Checker-closure pins (track PD adversarial review): the moved
# body now executes against the leaf's globals, so every global
# name it loads must resolve to the identical object it resolved
# to before the move; breaker state held in webhook_breaker must
# be cleared by the resident reset hook; the breaker-open denial
# path must answer through the leaf; import order must not
# change identity.

import builtins
import collections as _collections
import dis
import time as _time
from urllib.parse import urlsplit as _urlsplit

import webhook_breaker


def test_leaf_globals_are_the_identical_objects():
    fn = webhook_admission._webhook_admit
    loaded = {
        ins.argval for ins in dis.get_instructions(fn)
        if ins.opname == "LOAD_GLOBAL"}
    expected = {
        "time": _time,
        "collections": _collections,
        "urlsplit": _urlsplit,
        "_webhook_breaker_module": webhook_breaker,
        "_webhook_hourly_module": webhook_hourly,
        "_webhook_guard_lock": webhook_hourly._webhook_guard_lock,
        "_webhook_hits": webhook_hourly._webhook_hits,
        "_webhook_global_hits": webhook_hourly._webhook_global_hits,
        "_webhook_host_hits": webhook_hourly._webhook_host_hits,
        "_webhook_pending_backfill":
            webhook_hourly._webhook_pending_backfill,
    }
    for name, obj in expected.items():
        assert fn.__globals__[name] is obj, name
    builtin_names = {
        n for n in loaded
        if n not in expected and hasattr(builtins, n)}
    for name in builtin_names:
        assert fn.__globals__.get(name, getattr(builtins, name)) is (
            getattr(builtins, name)), name
    assert loaded <= set(expected) | builtin_names


def test_reset_clears_breaker_state(tmp_path):
    db_path = str(tmp_path / "guard3.db")
    key = (db_path, 5)
    webhook_guards._reset_webhook_guards()
    with webhook_hourly._webhook_guard_lock:
        webhook_breaker._webhook_failures[key] = 3
        webhook_breaker._webhook_open_until[key] = (
            _time.monotonic() + 60)
        webhook_breaker._webhook_probe_until[key] = (
            _time.monotonic() + 60)
    webhook_guards._reset_webhook_guards()
    assert webhook_breaker._webhook_failures == {}
    assert webhook_breaker._webhook_open_until == {}
    assert webhook_breaker._webhook_probe_until == {}


def test_admit_denied_while_circuit_open(tmp_path):
    db_path = str(tmp_path / "guard4.db")
    key = (db_path, 9)
    webhook_guards._reset_webhook_guards()
    try:
        with webhook_hourly._webhook_guard_lock:
            webhook_breaker._webhook_open_until[key] = (
                _time.monotonic() + 60)
        stop, claim = webhook_admission._webhook_admit(db_path, 9)
        assert stop == "circuit_open"
        assert claim is None
        assert (db_path, 9) not in webhook_admission._webhook_hits
    finally:
        webhook_guards._reset_webhook_guards()


def test_identity_when_guards_imported_first():
    code = (
        "import webhook_guards, monitor, webhook_admission;"
        "assert webhook_guards._webhook_admit is "
        "webhook_admission._webhook_admit;"
        "assert monitor._webhook_admit is "
        "webhook_admission._webhook_admit;"
        "print('ok')")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"
