"""Track QU pins: mail send counters live in mail_send_counters.

The counter dict, its lock, and the counters/_count functions
moved out of mail_caps into the leaf. mail_caps re-exports them
and mailer re-exports them from mail_caps, so the shared state
is the same object at every hop and increments through any
path are visible through all of them.
"""

import pickle
import subprocess
import sys
import threading
from pathlib import Path

import mail_caps
import mail_send_counters as leaf
import mailer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_reexport_identity_across_chain():
    assert mail_caps._counters is leaf._counters
    assert mail_caps._counters_lock is leaf._counters_lock
    assert mail_caps.counters is leaf.counters
    assert mail_caps._count is leaf._count
    assert mailer._counters is leaf._counters
    assert mailer._counters_lock is leaf._counters_lock
    assert mailer.counters is leaf.counters
    assert mailer._count is leaf._count


def test_module_home_is_leaf():
    assert leaf.counters.__module__ == "mail_send_counters"
    assert leaf._count.__module__ == "mail_send_counters"


def test_leaf_import_isolation_subprocess():
    code = (
        "import sys\n"
        "import mail_send_counters\n"
        "assert 'mail_caps' not in sys.modules\n"
        "assert 'mailer' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(REPO_ROOT),
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(leaf.counters)) is leaf.counters
    assert pickle.loads(pickle.dumps(leaf._count)) is leaf._count


def test_old_path_pickle_resolves_through_reexport():
    old_counters = pickle.loads(b"cmail_caps\ncounters\n.")
    old_count = pickle.loads(b"cmail_caps\n_count\n.")
    assert old_counters is leaf.counters
    assert old_count is leaf._count


def test_counter_keys_exact_and_int():
    snapshot = leaf.counters()
    assert set(snapshot) == {
        "sent", "failed", "dropped", "capped", "circuit_open"}
    assert all(isinstance(value, int) for value in snapshot.values())


def test_lock_is_a_threading_lock():
    assert type(leaf._counters_lock) is type(threading.Lock())


def test_count_round_trip_and_copy_isolation():
    before = leaf.counters()["sent"]
    try:
        assert leaf._count("sent") == before + 1
        assert mail_caps.counters()["sent"] == before + 1
        assert mailer.counters()["sent"] == before + 1
        snapshot = leaf.counters()
        snapshot["sent"] = before + 1000
        assert leaf.counters()["sent"] == before + 1
    finally:
        with leaf._counters_lock:
            leaf._counters["sent"] = before


def test_count_unknown_name_raises_and_does_not_add():
    try:
        leaf._count("bogus_counter_name")
    except KeyError:
        pass
    else:
        raise AssertionError("unknown counter name must raise KeyError")
    assert "bogus_counter_name" not in leaf.counters()
