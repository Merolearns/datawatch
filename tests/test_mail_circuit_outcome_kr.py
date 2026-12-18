"""Track KR: mail circuit outcome recording pins."""

import os
import subprocess
import sys

import mail_circuit
import mail_circuit_outcome
import mail_circuit_probe
import mail_guard_state
import mailer


def test_moved_name_identical():
    assert mail_circuit._record_outcome is (
        mail_circuit_outcome._record_outcome)
    assert mailer._record_outcome is (
        mail_circuit_outcome._record_outcome)
    assert mail_circuit_outcome._guard is (
        mail_guard_state._guard)
    assert mail_circuit_outcome._guard_lock is (
        mail_guard_state._guard_lock)
    assert mail_circuit_outcome._circuit_conn is (
        mail_guard_state._circuit_conn)
    assert mail_circuit_outcome._release_probe is (
        mail_circuit_probe._release_probe)
    assert mail_circuit_outcome.CIRCUIT_FAILURES == (
        mail_guard_state.CIRCUIT_FAILURES)


def test_leaf_imports_without_mail_circuit():
    code = (
        "import sys; import mail_circuit_outcome; "
        "assert 'mail_circuit' not in sys.modules; "
        "assert 'mailer' not in sys.modules; "
        "print('ok')"
    )
    env = dict(os.environ, DATAWATCH_DB="")
    out = subprocess.run(
        [sys.executable, "-c", code], env=env,
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_outcome_round_trip(tmp_path):
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        # Provider failures count up to the pause.
        for _ in range(mailer.CIRCUIT_FAILURES):
            mail_circuit_outcome._record_outcome(False)
        state = mailer.circuit_state()
        assert state["open"] is True
        assert state["resume"] is not None
        # Operator reset clears the open breaker.
        assert mailer.reset_circuit(actor_user_id=1) is True
        state = mailer.circuit_state()
        assert state["open"] is False
        assert state["failures"] == 0
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)


def test_recipient_error_does_not_count(tmp_path):
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        # Permanent recipient errors never pause mail.
        for _ in range(mailer.CIRCUIT_FAILURES + 2):
            mail_circuit_outcome._record_outcome(
                False, count_failure=False)
        state = mailer.circuit_state()
        assert state["open"] is False
        assert state["failures"] == 0
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)
