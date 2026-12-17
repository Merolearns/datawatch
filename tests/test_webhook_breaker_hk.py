"""Track HK pins: webhook circuit breaker lives in webhook_breaker."""

import subprocess
import sys

import monitor
import webhook_breaker
import webhook_guards

MOVED = [
    "WEBHOOK_CIRCUIT_FAILURES",
    "WEBHOOK_CIRCUIT_OPEN_SECONDS",
    "WEBHOOK_CIRCUIT_DECAY_SECONDS",
    "WEBHOOK_CIRCUIT_PROBE_SECONDS",
    "_webhook_failures",
    "_webhook_open_until",
    "_webhook_probe_until",
    "_webhook_circuit_dbs",
    "_circuit_conn",
    "_circuit_state_persisted",
    "_claim_probe_persisted",
    "_release_probe_persisted",
    "_renew_probe_claim",
    "_note_webhook_outcome",
    "webhook_circuit_resume",
    "webhook_circuit_probe_until",
    "reset_webhook_circuit",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(webhook_guards, name) is getattr(
            webhook_breaker, name), name
        assert getattr(monitor, name) is getattr(
            webhook_breaker, name), name
    assert webhook_breaker.WEBHOOK_CIRCUIT_FAILURES == 5
    assert webhook_breaker.WEBHOOK_CIRCUIT_OPEN_SECONDS == 900
    assert webhook_breaker.WEBHOOK_CIRCUIT_DECAY_SECONDS == 3600
    assert webhook_breaker.WEBHOOK_CIRCUIT_PROBE_SECONDS == 60


def test_leaf_imports_without_webhook_guards():
    code = (
        "import sys, webhook_breaker; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(webhook_breaker.WEBHOOK_CIRCUIT_FAILURES)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert int(out.stdout.strip()) == 5


def test_breaker_open_and_reset_round_trip(tmp_path):
    db = str(tmp_path / "breaker.db")
    webhook_guards._reset_webhook_guards()
    try:
        for _ in range(webhook_breaker.WEBHOOK_CIRCUIT_FAILURES):
            webhook_breaker._note_webhook_outcome(
                db, 7, {"ok": False})
        assert webhook_breaker.webhook_circuit_resume(db, 7)
        stop, claim = webhook_guards._webhook_admit(
            db, 7, "https://hooks.example.com/x")
        assert stop == "circuit_open"
        assert claim is None
        webhook_breaker.reset_webhook_circuit(db, 7)
        assert webhook_breaker.webhook_circuit_resume(db, 7) is None
        stop, claim = webhook_guards._webhook_admit(
            db, 7, "https://hooks.example.com/x")
        assert stop is None
        assert claim is None
    finally:
        webhook_guards._reset_webhook_guards()


def test_success_outcome_keeps_breaker_closed(tmp_path):
    db = str(tmp_path / "breaker.db")
    webhook_guards._reset_webhook_guards()
    try:
        webhook_breaker._note_webhook_outcome(db, 3, {"ok": False})
        webhook_breaker._note_webhook_outcome(db, 3, {"ok": True})
        assert webhook_breaker._circuit_state_persisted(db, 3) == (
            0.0, 0.0)
        assert webhook_breaker.webhook_circuit_probe_until(
            db, 3) is None
    finally:
        webhook_guards._reset_webhook_guards()
