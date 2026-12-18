"""Track KT pins: breaker outcome recording lives in
webhook_breaker_outcome."""

import subprocess
import sys

import monitor
import webhook_breaker
import webhook_breaker_outcome
import webhook_breaker_probe
import webhook_guards
import webhook_hourly

MOVED = [
    "WEBHOOK_CIRCUIT_FAILURES",
    "WEBHOOK_CIRCUIT_OPEN_SECONDS",
    "WEBHOOK_CIRCUIT_DECAY_SECONDS",
    "_webhook_failures",
    "_webhook_open_until",
    "_webhook_circuit_dbs",
    "_note_webhook_outcome",
]


def test_moved_names_identical():
    for name in MOVED:
        leaf = getattr(webhook_breaker_outcome, name)
        assert getattr(webhook_breaker, name) is leaf, name
        assert getattr(webhook_guards, name) is leaf, name
        assert getattr(monitor, name) is leaf, name
    assert webhook_breaker_outcome._circuit_conn is (
        webhook_breaker_probe._circuit_conn)
    assert webhook_breaker_outcome._webhook_probe_until is (
        webhook_breaker_probe._webhook_probe_until)
    assert webhook_breaker_outcome._webhook_guard_lock is (
        webhook_hourly._webhook_guard_lock)
    assert webhook_breaker_outcome.logger.name == "webhook_guards"


def test_leaf_imports_without_breaker():
    code = (
        "import sys, webhook_breaker_outcome; "
        "assert 'webhook_breaker' not in sys.modules; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(webhook_breaker_outcome.WEBHOOK_CIRCUIT_FAILURES)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert int(out.stdout.strip()) == 5


def test_outcome_open_and_reset_round_trip(tmp_path):
    db = str(tmp_path / "breaker.db")
    webhook_guards._reset_webhook_guards()
    try:
        for _ in range(
                webhook_breaker_outcome.WEBHOOK_CIRCUIT_FAILURES):
            webhook_breaker_outcome._note_webhook_outcome(
                db, 7, {"ok": False})
        assert webhook_breaker.webhook_circuit_resume(db, 7)
        webhook_breaker.reset_webhook_circuit(db, 7)
        assert webhook_breaker.webhook_circuit_resume(db, 7) is None
    finally:
        webhook_guards._reset_webhook_guards()


def test_success_and_non_dict_outcomes(tmp_path):
    db = str(tmp_path / "breaker.db")
    webhook_guards._reset_webhook_guards()
    try:
        webhook_breaker_outcome._note_webhook_outcome(
            db, 3, "not a dict")
        assert webhook_breaker.webhook_circuit_resume(db, 3) is None
        webhook_breaker_outcome._note_webhook_outcome(
            db, 3, {"ok": False})
        webhook_breaker_outcome._note_webhook_outcome(
            db, 3, {"ok": True})
        assert webhook_breaker._circuit_state_persisted(db, 3) == (
            0.0, 0.0)
        assert webhook_breaker.webhook_circuit_resume(db, 3) is None
    finally:
        webhook_guards._reset_webhook_guards()
