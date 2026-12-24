"""Track PV pins: the webhook circuit breaker constants,
in-process mirror state, mirror fallback, and post-outcome
mirror sync live in webhook_breaker_mirror;
webhook_breaker_outcome re-exports every name, so identity
holds across the whole re-export chain and behavior is
unchanged on both the persisted and mirror paths.
"""

import subprocess
import sys
import time

import webhook_breaker
import webhook_breaker_mirror
import webhook_breaker_outcome
import webhook_breaker_probe
import webhook_guards

_MOVED_CONSTANTS = (
    "WEBHOOK_CIRCUIT_FAILURES",
    "WEBHOOK_CIRCUIT_OPEN_SECONDS",
    "WEBHOOK_CIRCUIT_DECAY_SECONDS",
)
_MOVED_STATE = (
    "_webhook_failures",
    "_webhook_open_until",
    "_webhook_circuit_dbs",
)
_MOVED_FUNCTIONS = (
    "_note_outcome_mirror",
    "_sync_outcome_mirror",
)


def test_moved_names_are_identical_objects():
    for name in _MOVED_CONSTANTS + _MOVED_STATE:
        leaf = getattr(webhook_breaker_mirror, name)
        assert getattr(webhook_breaker_outcome, name) is leaf
        assert getattr(webhook_breaker, name) is leaf
        assert getattr(webhook_guards, name) is leaf
    for name in _MOVED_FUNCTIONS:
        leaf = getattr(webhook_breaker_mirror, name)
        assert getattr(webhook_breaker_outcome, name) is leaf


def test_constant_values_unchanged():
    assert webhook_breaker_mirror.WEBHOOK_CIRCUIT_FAILURES == 5
    assert webhook_breaker_mirror.WEBHOOK_CIRCUIT_OPEN_SECONDS == 900
    assert webhook_breaker_mirror.WEBHOOK_CIRCUIT_DECAY_SECONDS == 3600


def test_leaf_does_not_import_the_outcome_module():
    code = (
        "import sys, webhook_breaker_mirror; "
        "print('webhook_breaker_outcome' in sys.modules)")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def _bad_db(tmp_path):
    # A path inside a directory that does not exist makes
    # the persisted write fail, forcing the mirror path.
    return str(tmp_path / "missing-dir" / "breaker.db")


def test_mirror_fallback_counts_failures_and_opens(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 101)
    threshold = webhook_breaker_mirror.WEBHOOK_CIRCUIT_FAILURES
    for i in range(1, threshold):
        webhook_breaker_outcome._note_webhook_outcome(
            db_path, 101, {"ok": False})
        assert webhook_breaker_mirror._webhook_failures[key][0] == i
        assert key not in webhook_breaker_mirror._webhook_open_until
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 101, {"ok": False})
    assert key not in webhook_breaker_mirror._webhook_failures
    open_until = webhook_breaker_mirror._webhook_open_until[key]
    remaining = open_until - time.monotonic()
    assert 0 < remaining <= (
        webhook_breaker_mirror.WEBHOOK_CIRCUIT_OPEN_SECONDS)


def test_mirror_fallback_success_clears_state(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 102)
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 102, {"ok": False})
    assert key in webhook_breaker_mirror._webhook_failures
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 102, {"ok": True})
    assert key not in webhook_breaker_mirror._webhook_failures
    assert key not in webhook_breaker_mirror._webhook_open_until
    assert key not in webhook_breaker_probe._webhook_probe_until


def test_mirror_fallback_decay_resets_old_failures(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 103)
    stale = time.monotonic() - (
        webhook_breaker_mirror.WEBHOOK_CIRCUIT_DECAY_SECONDS + 10)
    webhook_breaker_mirror._webhook_failures[key] = (4, stale)
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 103, {"ok": False})
    assert webhook_breaker_mirror._webhook_failures[key][0] == 1


def test_mirror_probe_failure_reopens_for_a_full_pause(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 104)
    probe_until = time.monotonic() + 30
    webhook_breaker_mirror._webhook_open_until[key] = (
        time.monotonic() - 1)
    webhook_breaker_probe._webhook_probe_until[key] = probe_until
    try:
        outcome = webhook_breaker_mirror._note_outcome_mirror(
            db_path, 104, {"ok": False},
            probe_claim=("mirror", probe_until))
    finally:
        webhook_breaker_probe._webhook_probe_until.pop(key, None)
        webhook_breaker_mirror._webhook_open_until.pop(key, None)
    assert outcome == (True, None)


def test_mirror_stale_generation_failure_is_ignored(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 105)
    webhook_breaker_mirror._webhook_open_until[key] = (
        time.monotonic() - 1)
    try:
        outcome = webhook_breaker_mirror._note_outcome_mirror(
            db_path, 105, {"ok": False})
        assert outcome is None
        assert webhook_breaker_mirror._webhook_open_until[key] <= (
            time.monotonic())
    finally:
        webhook_breaker_mirror._webhook_open_until.pop(key, None)


def test_sync_outcome_mirror_records_db_and_state():
    db_path = "pv-sync.db"
    key = (db_path, 106)
    webhook_breaker_mirror._sync_outcome_mirror(
        db_path, key, {"ok": False}, False, 2)
    assert db_path in webhook_breaker_mirror._webhook_circuit_dbs
    assert webhook_breaker_mirror._webhook_failures[key][0] == 2
    webhook_breaker_mirror._sync_outcome_mirror(
        db_path, key, {"ok": True}, False, None)
    assert key not in webhook_breaker_mirror._webhook_failures


def test_persisted_round_trip_still_opens_and_clears(tmp_path):
    db_path = str(tmp_path / "breaker.db")
    key = (db_path, 107)
    threshold = webhook_breaker_mirror.WEBHOOK_CIRCUIT_FAILURES
    for _ in range(threshold):
        webhook_breaker_outcome._note_webhook_outcome(
            db_path, 107, {"ok": False})
    state = webhook_breaker_probe._circuit_state_persisted(
        db_path, 107)
    assert state is not None and state[0] > time.time()
    assert key in webhook_breaker_mirror._webhook_open_until
    # A plain success while the pause runs is stale by
    # design; a privileged (bypass) success clears it.
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 107, {"ok": True}, bypass=True)
    state = webhook_breaker_probe._circuit_state_persisted(
        db_path, 107)
    assert state == (0.0, 0.0)
    assert key not in webhook_breaker_mirror._webhook_open_until


def test_non_dict_result_is_a_no_op(tmp_path):
    db_path = _bad_db(tmp_path)
    key = (db_path, 108)
    webhook_breaker_outcome._note_webhook_outcome(
        db_path, 108, None)
    assert key not in webhook_breaker_mirror._webhook_failures
    assert key not in webhook_breaker_mirror._webhook_open_until
