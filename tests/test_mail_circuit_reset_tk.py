"""Track TK pins: operator reset leaf (mail_circuit_reset).

The reset body moved from mail_circuit into
mail_circuit_reset; mail_circuit and mailer re-export
the identical function object. The leaf resolves
circuit_state and _circuit_conn through the
mail_circuit module object at call time, and binds
the shared guard state from mail_guard_state.
"""

import json
import pickle
import sqlite3
import subprocess
import sys

import pytest

import mail_circuit
import mail_circuit_reset
import mail_guard_state
import mailer


@pytest.fixture()
def fresh_breaker(tmp_path):
    db_path = str(tmp_path / "guard.db")
    mailer.set_db_path(db_path)
    with mail_guard_state._guard_lock:
        mail_guard_state._guard["consecutive_failures"] = 0
        mail_guard_state._guard["open_until"] = 0.0
        mail_guard_state._guard["last_failure_at"] = 0.0
        mail_guard_state._guard["probe_until"] = 0.0
    return db_path


def _open_breaker():
    for _ in range(mail_circuit.CIRCUIT_FAILURES):
        mailer._record_outcome(False)


def _audit_rows(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT actor_user_id, event_type, metadata_json "
            "FROM audit_log ORDER BY id").fetchall()
    finally:
        conn.close()


def test_reexport_identity():
    assert mail_circuit.reset_circuit is mail_circuit_reset.reset_circuit
    assert mailer.reset_circuit is mail_circuit_reset.reset_circuit


def test_module_home():
    assert mail_circuit_reset.reset_circuit.__module__ == \
        "mail_circuit_reset"


def test_guard_and_logger_identity():
    assert mail_circuit_reset._guard is mail_guard_state._guard
    assert mail_circuit_reset._guard_lock is \
        mail_guard_state._guard_lock
    assert mail_circuit_reset._guard is mail_circuit._guard
    assert mail_circuit_reset.logger is mail_circuit.logger
    assert mail_circuit_reset.logger.name == "mailer"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import mail_circuit_reset\n"
        "assert 'mailer' not in sys.modules\n"
        "assert 'mail_circuit' in sys.modules\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(mail_circuit_reset.reset_circuit, protocol=2)
    assert pickle.loads(blob) is mail_circuit_reset.reset_circuit
    blob = pickle.dumps(mail_circuit.reset_circuit, protocol=2)
    assert pickle.loads(blob) is mail_circuit_reset.reset_circuit


def test_reset_open_breaker_round_trip(fresh_breaker):
    _open_breaker()
    assert mailer.circuit_state()["open"] is True
    assert mailer.reset_circuit(actor_user_id=7) is True
    state = mailer.circuit_state()
    assert state["open"] is False
    assert state["failures"] == 0
    rows = _audit_rows(fresh_breaker)
    assert len(rows) == 1
    actor, event_type, metadata_json = rows[0]
    assert actor == 7
    assert event_type == "mail_circuit_reset"
    metadata = json.loads(metadata_json)
    assert metadata["was_open"] is True
    # Opening the breaker zeroes the persisted failure
    # count (pre-existing behavior), so the audited
    # count before this reset is 0, not the threshold.
    assert metadata["failures_before"] == 0


def test_reset_closed_breaker_returns_false(fresh_breaker):
    assert mailer.circuit_state()["open"] is False
    assert mailer.reset_circuit(actor_user_id=3) is False
    rows = _audit_rows(fresh_breaker)
    assert len(rows) == 1
    metadata = json.loads(rows[0][2])
    assert metadata["was_open"] is False
    assert metadata["failures_before"] == 0


def test_state_patch_on_mail_circuit_governs_reset(
        fresh_breaker, monkeypatch):
    fake = {"open": True, "resume": None, "failures": 4,
            "probe": False, "probe_resume": None}
    monkeypatch.setattr(mail_circuit, "circuit_state", lambda: fake)
    assert mail_circuit_reset.reset_circuit(actor_user_id=1) is True
    rows = _audit_rows(fresh_breaker)
    assert len(rows) == 1
    metadata = json.loads(rows[0][2])
    assert metadata["failures_before"] == 4


def test_conn_patch_on_mail_circuit_governs_reset(
        fresh_breaker, monkeypatch):
    _open_breaker()
    assert mailer.circuit_state()["open"] is True
    monkeypatch.setattr(mail_circuit, "_circuit_conn", lambda: None)
    # No database configured through the patched seam:
    # the mirror alone is cleared and the reset reports
    # the open state it saw.
    assert mail_circuit_reset.reset_circuit(actor_user_id=1) is True
    with mail_guard_state._guard_lock:
        assert mail_guard_state._guard["consecutive_failures"] == 0
        assert mail_guard_state._guard["open_until"] == 0.0


def test_leaf_patch_does_not_rebind_facade(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        mail_circuit_reset, "reset_circuit", sentinel)
    assert mail_circuit.reset_circuit is not sentinel
    assert mailer.reset_circuit is not sentinel


def test_facade_patch_does_not_rebind_leaf_or_mailer(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        mail_circuit, "reset_circuit", sentinel)
    assert mail_circuit_reset.reset_circuit is not sentinel
    assert mailer.reset_circuit is not sentinel


def test_old_path_pickle_resolves_through_reexport():
    fn = mail_circuit_reset.reset_circuit
    original_module = fn.__module__
    try:
        fn.__module__ = "mail_circuit"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original_module
    assert pickle.loads(blob) is fn


def test_guard_mutation_through_mail_circuit_governs_leaf():
    # The guard dict is one shared object: writing
    # through the mail_circuit binding is visible to
    # the leaf, which binds the identical object.
    with mail_guard_state._guard_lock:
        mail_circuit._guard["consecutive_failures"] = 9
        try:
            assert mail_circuit_reset._guard[
                "consecutive_failures"] == 9
        finally:
            mail_circuit._guard["consecutive_failures"] = 0
