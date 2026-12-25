"""Track RQ pins: the webhook circuit breaker outcome
recording body lives in webhook_breaker_outcome_record.

The body moved verbatim; webhook_breaker_outcome
re-exports it, so the whole caller chain keeps the
identical function object. The leaf binds the breaker
constants, the mirror state, and the mirror helpers
from webhook_breaker_mirror, their canonical home.
"""

import pickle
import sqlite3
import subprocess
import sys

import webhook_breaker
import webhook_breaker_mirror
import webhook_breaker_outcome
import webhook_breaker_outcome_record as record
import webhook_test_send


def test_reexport_identity():
    assert record._note_webhook_outcome is (
        webhook_breaker_outcome._note_webhook_outcome)
    assert webhook_breaker._note_webhook_outcome is (
        record._note_webhook_outcome)
    assert webhook_test_send._note_webhook_outcome is (
        record._note_webhook_outcome)


def test_module_home():
    assert record._note_webhook_outcome.__module__ == (
        "webhook_breaker_outcome_record")


def test_collaborator_identity():
    assert record.WEBHOOK_CIRCUIT_FAILURES == (
        webhook_breaker_mirror.WEBHOOK_CIRCUIT_FAILURES)
    assert record.WEBHOOK_CIRCUIT_OPEN_SECONDS == (
        webhook_breaker_mirror.WEBHOOK_CIRCUIT_OPEN_SECONDS)
    assert record.WEBHOOK_CIRCUIT_DECAY_SECONDS == (
        webhook_breaker_mirror.WEBHOOK_CIRCUIT_DECAY_SECONDS)
    assert record._webhook_failures is (
        webhook_breaker_mirror._webhook_failures)
    assert record._webhook_open_until is (
        webhook_breaker_mirror._webhook_open_until)
    assert record._note_outcome_mirror is (
        webhook_breaker_mirror._note_outcome_mirror)
    assert record._sync_outcome_mirror is (
        webhook_breaker_mirror._sync_outcome_mirror)
    assert record.logger.name == "webhook_guards"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import webhook_breaker_outcome_record\n"
        "assert 'webhook_breaker_outcome' not in sys.modules\n"
        "print('isolated')\n")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(record._note_webhook_outcome, protocol=2)
    assert pickle.loads(blob) is record._note_webhook_outcome


def test_old_path_pickle_resolves_through_reexport():
    blob = (b"cwebhook_breaker_outcome\n"
            b"_note_webhook_outcome\n.")
    assert pickle.loads(blob) is record._note_webhook_outcome


def _row(db_path, dataset_id):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT failures, last_failure_at, open_until, "
            "probe_until FROM webhook_circuit "
            "WHERE dataset_id = ?", (dataset_id,)).fetchone()
    finally:
        conn.close()


def test_non_dict_result_is_noop(tmp_path):
    db = tmp_path / "circuit.db"
    record._note_webhook_outcome(str(db), 1, None)
    record._note_webhook_outcome(str(db), 1, "ok")
    assert not db.exists()


def test_failures_accumulate_then_open(tmp_path):
    db = str(tmp_path / "circuit.db")
    total = record.WEBHOOK_CIRCUIT_FAILURES
    for _ in range(total - 1):
        record._note_webhook_outcome(db, 7, {"ok": False})
    row = _row(db, 7)
    assert row is not None
    assert row[0] == total - 1
    assert row[2] == 0
    record._note_webhook_outcome(db, 7, {"ok": False})
    row = _row(db, 7)
    assert row[0] == 0
    assert row[2] > 0
    key = (db, 7)
    assert key in record._webhook_open_until
    record._webhook_open_until.pop(key, None)
    record._webhook_failures.pop(key, None)
    record._webhook_probe_until.pop(key, None)
    record._webhook_circuit_dbs.discard(db)


def test_success_clears_failures(tmp_path):
    db = str(tmp_path / "circuit.db")
    record._note_webhook_outcome(db, 9, {"ok": False})
    record._note_webhook_outcome(db, 9, {"ok": False})
    assert _row(db, 9) is not None
    record._note_webhook_outcome(db, 9, {"ok": True})
    assert _row(db, 9) is None


def test_decay_resets_stale_count(tmp_path):
    db = str(tmp_path / "circuit.db")
    conn = record._circuit_conn(db)
    try:
        conn.execute(
            "INSERT INTO webhook_circuit "
            "(dataset_id, failures, open_until, "
            "last_failure_at, probe_until) "
            "VALUES (?, ?, 0, ?, 0)",
            (11, 3, 1000.0))
        conn.commit()
    finally:
        conn.close()
    record._note_webhook_outcome(db, 11, {"ok": False})
    row = _row(db, 11)
    assert row[0] == 1


def test_leaf_constant_patch_governs(monkeypatch, tmp_path):
    db = str(tmp_path / "circuit.db")
    monkeypatch.setattr(
        record, "WEBHOOK_CIRCUIT_FAILURES", 2)
    record._note_webhook_outcome(db, 13, {"ok": False})
    assert _row(db, 13)[2] == 0
    record._note_webhook_outcome(db, 13, {"ok": False})
    assert _row(db, 13)[2] > 0
    key = (db, 13)
    record._webhook_open_until.pop(key, None)
    record._webhook_circuit_dbs.discard(db)


def test_resident_constant_patch_does_not_govern(
        monkeypatch, tmp_path):
    db = str(tmp_path / "circuit.db")
    monkeypatch.setattr(
        webhook_breaker_outcome, "WEBHOOK_CIRCUIT_FAILURES", 1)
    record._note_webhook_outcome(db, 15, {"ok": False})
    row = _row(db, 15)
    assert row[0] == 1
    assert row[2] == 0


def test_resident_conn_patch_does_not_govern(
        monkeypatch, tmp_path):
    db = str(tmp_path / "circuit.db")

    def broken_conn(path):
        raise sqlite3.OperationalError("gone")

    monkeypatch.setattr(
        webhook_breaker_outcome, "_circuit_conn", broken_conn)
    record._note_webhook_outcome(db, 19, {"ok": False})
    row = _row(db, 19)
    assert row[0] == 1
    assert row[2] == 0


def test_mirror_fallback_on_persist_failure(
        monkeypatch, tmp_path):
    db = str(tmp_path / "circuit.db")

    def broken_conn(path):
        raise sqlite3.OperationalError("gone")

    monkeypatch.setattr(record, "_circuit_conn", broken_conn)
    key = (db, 17)
    try:
        for _ in range(record.WEBHOOK_CIRCUIT_FAILURES - 1):
            record._note_webhook_outcome(db, 17, {"ok": False})
        assert record._webhook_failures[key][0] == (
            record.WEBHOOK_CIRCUIT_FAILURES - 1)
        record._note_webhook_outcome(db, 17, {"ok": False})
        assert key in record._webhook_open_until
        assert key not in record._webhook_failures
    finally:
        record._webhook_failures.pop(key, None)
        record._webhook_open_until.pop(key, None)
        record._webhook_circuit_dbs.discard(db)
