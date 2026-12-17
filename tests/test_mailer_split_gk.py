"""Track GK: mail circuit breaker extraction pins."""

import subprocess
import sys

import mail_circuit
import mailer

MOVED = [
    "CIRCUIT_DECAY_SECONDS",
    "CIRCUIT_FAILURES",
    "CIRCUIT_OPEN_SECONDS",
    "CIRCUIT_PROBE_SECONDS",
    "_circuit_admit",
    "_circuit_blocked",
    "_circuit_conn",
    "_circuit_state_persisted",
    "_claim_probe_persisted",
    "_guard",
    "_guard_db_path",
    "_guard_lock",
    "_record_outcome",
    "_release_probe",
    "circuit_state",
    "reset_circuit",
    "set_db_path",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mailer, name) is getattr(mail_circuit, name), name
    assert mailer.CIRCUIT_FAILURES == 5
    assert mailer.CIRCUIT_OPEN_SECONDS == 900


def test_leaf_imports_without_mailer():
    code = (
        "import sys; import mail_circuit; "
        "assert 'mailer' not in sys.modules; "
        "print(mail_circuit.circuit_state()['open'])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_breaker_round_trip(tmp_path):
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        assert mailer.circuit_state()["open"] is False
        for _ in range(mailer.CIRCUIT_FAILURES):
            mailer._record_outcome(False)
        state = mailer.circuit_state()
        assert state["open"] is True
        assert state["resume"]
        assert mailer._circuit_blocked() is True
        assert mailer.reset_circuit(actor_user_id=1) is True
        assert mailer.circuit_state()["open"] is False
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)


def test_guard_db_path_registration(tmp_path):
    mailer.set_db_path(str(tmp_path / "x.db"))
    try:
        assert mailer._guard_db_path() == str(tmp_path / "x.db")
        mailer.set_db_path(":memory:")
        assert mailer._guard_db_path() is None
    finally:
        mailer.set_db_path(None)
