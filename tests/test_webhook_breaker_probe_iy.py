"""Track IY pins: breaker persisted state and probe claim
live in webhook_breaker_probe."""

import subprocess
import sys
import time

import monitor
import webhook_breaker
import webhook_breaker_probe
import webhook_guards

MOVED = [
    "WEBHOOK_CIRCUIT_PROBE_SECONDS",
    "_webhook_probe_until",
    "_circuit_conn",
    "_circuit_state_persisted",
    "_claim_probe_persisted",
    "_release_probe_persisted",
    "_renew_probe_claim",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(webhook_breaker, name) is getattr(
            webhook_breaker_probe, name), name
        assert getattr(webhook_guards, name) is getattr(
            webhook_breaker_probe, name), name
        assert getattr(monitor, name) is getattr(
            webhook_breaker_probe, name), name
    assert webhook_breaker_probe.WEBHOOK_CIRCUIT_PROBE_SECONDS == 60


def test_leaf_imports_without_webhook_breaker():
    code = (
        "import sys, webhook_breaker_probe; "
        "assert 'webhook_breaker' not in sys.modules; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(webhook_breaker_probe.WEBHOOK_CIRCUIT_PROBE_SECONDS)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert int(out.stdout.strip()) == 60


def _seed_expired_pause(db, dataset_id):
    conn = webhook_breaker_probe._circuit_conn(db)
    try:
        conn.execute(
            "INSERT INTO webhook_circuit "
            "(dataset_id, failures, open_until, probe_until) "
            "VALUES (?, 0, ?, 0)",
            (dataset_id, time.time() - 10))
        conn.commit()
    finally:
        conn.close()


def test_claim_release_round_trip(tmp_path):
    db = str(tmp_path / "breaker.db")
    assert webhook_breaker_probe._circuit_state_persisted(
        db, 7) == (0.0, 0.0)
    _seed_expired_pause(db, 7)
    open_until, probe_until = (
        webhook_breaker_probe._circuit_state_persisted(db, 7))
    assert 0 < open_until <= time.time()
    assert probe_until == 0.0
    claim = webhook_breaker_probe._claim_probe_persisted(db, 7)
    assert claim is not None and claim > time.time()
    # A second delivery cannot take the same probe slot.
    assert webhook_breaker_probe._claim_probe_persisted(
        db, 7) is None
    # Only the exact claim is released.
    webhook_breaker_probe._release_probe_persisted(db, 7, claim + 1)
    assert webhook_breaker_probe._claim_probe_persisted(
        db, 7) is None
    webhook_breaker_probe._release_probe_persisted(db, 7, claim)
    assert webhook_breaker_probe._claim_probe_persisted(
        db, 7) is not None


def test_renew_probe_claim_round_trip(tmp_path):
    db = str(tmp_path / "breaker.db")
    webhook_guards._reset_webhook_guards()
    try:
        _seed_expired_pause(db, 9)
        claim = webhook_breaker_probe._claim_probe_persisted(db, 9)
        renewed = webhook_breaker_probe._renew_probe_claim(
            db, 9, ("db", claim))
        assert renewed is not None and renewed[0] == "db"
        assert renewed[1] >= claim
        # A successor claim means the stale one drops.
        assert webhook_breaker_probe._renew_probe_claim(
            db, 9, ("db", claim + 999)) is None
        assert webhook_breaker_probe._renew_probe_claim(
            db, 9, None) is None
        # Mirror claims renew only for their owner.
        key = (db, 9)
        webhook_breaker_probe._webhook_probe_until[key] = (
            time.monotonic() - 1)
        mirror = webhook_breaker_probe._renew_probe_claim(
            db, 9, ("mirror", webhook_breaker_probe
                    ._webhook_probe_until[key]))
        assert mirror is not None and mirror[0] == "mirror"
        assert mirror[1] > time.monotonic()
        assert webhook_breaker_probe._renew_probe_claim(
            db, 9, ("mirror", mirror[1] + 999)) is None
    finally:
        webhook_guards._reset_webhook_guards()
