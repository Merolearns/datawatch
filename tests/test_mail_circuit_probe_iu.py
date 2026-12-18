"""Track IU: mail circuit probe admission extraction pins."""

import os
import subprocess
import sys
import time

import mail_caps
import mail_circuit
import mail_circuit_probe
import mail_guard_state
import mailer

MOVED = [
    "_circuit_admit",
    "_circuit_blocked",
    "_circuit_state_persisted",
    "_claim_probe_persisted",
    "_release_probe",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mail_circuit, name) is getattr(
            mail_circuit_probe, name), name
        assert getattr(mailer, name) is getattr(
            mail_circuit_probe, name), name
    for name in ("_circuit_admit", "_circuit_blocked",
                 "_release_probe"):
        assert getattr(mail_caps, name) is getattr(
            mail_circuit_probe, name), name
    assert mail_circuit_probe._guard is mail_guard_state._guard
    assert mail_circuit_probe._guard_lock is (
        mail_guard_state._guard_lock)
    assert mail_circuit_probe._circuit_conn is (
        mail_guard_state._circuit_conn)
    assert mail_circuit_probe.CIRCUIT_PROBE_SECONDS == 60


def test_leaf_imports_without_mail_circuit():
    code = (
        "import sys; import mail_circuit_probe; "
        "assert 'mail_circuit' not in sys.modules; "
        "assert 'mailer' not in sys.modules; "
        "assert 'mail_caps' not in sys.modules; "
        "print(mail_circuit_probe._circuit_blocked())"
    )
    env = dict(os.environ, DATAWATCH_DB="")
    out = subprocess.run(
        [sys.executable, "-c", code], env=env,
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_persisted_probe_round_trip(tmp_path):
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        # Reset mutates the shared guard in place, so
        # leaf and resident still share one dict/lock.
        assert mail_circuit_probe._guard is (
            mail_guard_state._guard)
        assert mail_circuit_probe._guard_lock is (
            mail_guard_state._guard_lock)
        conn = mail_guard_state._circuit_conn()
        try:
            conn.execute(
                "INSERT INTO mail_circuit "
                "(id, failures, open_until, "
                "last_failure_at, probe_until) "
                "VALUES (1, 0, ?, 0, 0)",
                (time.time() - 1,))
            conn.commit()
        finally:
            conn.close()
        # Expired pause with no probe claimed does not
        # block queueing; admission claims the probe.
        assert mail_circuit_probe._circuit_blocked() is False
        blocked, claim = mail_circuit_probe._circuit_admit()
        assert blocked is None
        assert claim is not None and claim[0] == "db"
        assert mail_circuit_probe._circuit_blocked() is True
        # Exact-value release hands the slot back.
        mail_circuit_probe._release_probe(claim)
        assert mail_circuit_probe._circuit_blocked() is False
        blocked, claim = mail_circuit_probe._circuit_admit()
        assert blocked is None
        assert claim is not None and claim[0] == "db"
        # A second send cannot take the claimed probe.
        blocked, second = mail_circuit_probe._circuit_admit()
        assert blocked == "circuit_open"
        assert second is None
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)


def test_mirror_probe_round_trip(monkeypatch):
    monkeypatch.delenv("DATAWATCH_DB", raising=False)
    mailer.set_db_path(None)
    try:
        mailer._reset_send_guards()
        with mail_guard_state._guard_lock:
            mail_guard_state._guard["open_until"] = (
                time.monotonic() - 1)
            mail_guard_state._guard["probe_until"] = 0.0
        assert mail_circuit_probe._circuit_blocked() is False
        blocked, claim = mail_circuit_probe._circuit_admit()
        assert blocked is None
        assert claim is not None and claim[0] == "mirror"
        assert mail_circuit_probe._circuit_blocked() is True
        blocked, second = mail_circuit_probe._circuit_admit()
        assert blocked == "circuit_open"
        assert second is None
        mail_circuit_probe._release_probe(claim)
        assert mail_circuit_probe._circuit_blocked() is False
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)
