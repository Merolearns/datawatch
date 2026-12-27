"""Track VL pins: the success half of _note_webhook_outcome
(the stale-generation refusal and the row clear) lives in
webhook_breaker_success; webhook_breaker_outcome_record
binds it and calls it at the exact original position.
"""

import dis
import pickle
import subprocess
import sys
import time

import webhook_breaker_mirror as mirror
import webhook_breaker_outcome as outcome
import webhook_breaker_outcome_record as record
import webhook_breaker_success as success
from webhook_breaker_probe import _circuit_conn


def _seed(db, dataset_id, failures=0, open_until=0.0,
          last_failure_at=0.0, probe_until=0.0):
    conn = _circuit_conn(db)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO webhook_circuit "
            "(dataset_id, failures, open_until, "
            "last_failure_at, probe_until) "
            "VALUES (?, ?, ?, ?, ?)",
            (dataset_id, failures, open_until,
             last_failure_at, probe_until))
        conn.commit()
    finally:
        conn.close()


def _row(db, dataset_id):
    conn = _circuit_conn(db)
    try:
        row = conn.execute(
            "SELECT failures, last_failure_at, open_until, "
            "probe_until FROM webhook_circuit "
            "WHERE dataset_id = ?", (dataset_id,)).fetchone()
        conn.commit()
        return row
    finally:
        conn.close()


def test_leaf_binding_identity():
    assert record._record_webhook_success is (
        success._record_webhook_success)


def test_module_homes():
    assert success._record_webhook_success.__module__ == (
        "webhook_breaker_success")
    assert record._note_webhook_outcome.__module__ == (
        "webhook_breaker_outcome_record")


def test_outcome_identity_chain_unchanged():
    assert outcome._note_webhook_outcome is (
        record._note_webhook_outcome)


def test_leaf_imports_nothing_from_the_app():
    code = (
        "import sys\n"
        "import webhook_breaker_success\n"
        "for name in ('webhook_breaker_outcome_record',\n"
        "             'webhook_breaker_outcome',\n"
        "             'webhook_breaker', 'store', 'app',\n"
        "             'monitor'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "isolated" in proc.stdout


def test_both_import_orders():
    for code in (
            "import webhook_breaker_success\n"
            "import webhook_breaker_outcome_record\n"
            "assert (webhook_breaker_outcome_record"
            "._record_webhook_success is "
            "webhook_breaker_success"
            "._record_webhook_success)\n",
            "import webhook_breaker_outcome_record\n"
            "import webhook_breaker_success\n"
            "assert (webhook_breaker_outcome_record"
            "._record_webhook_success is "
            "webhook_breaker_success"
            "._record_webhook_success)\n"):
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_pickle_by_leaf_path_protocol2():
    blob = pickle.dumps(
        success._record_webhook_success, protocol=2)
    assert pickle.loads(blob) is (
        success._record_webhook_success)


def test_pickle_resident_path_unchanged():
    blob = pickle.dumps(
        record._note_webhook_outcome, protocol=2)
    assert pickle.loads(blob) is record._note_webhook_outcome


def test_leaf_globals_are_builtins_only():
    names = {
        ins.argval for ins in dis.get_instructions(
            success._record_webhook_success)
        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME")}
    assert names == {"bool"}


def test_leaf_current_success_deletes(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 1, failures=3, last_failure_at=now)
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 1, now, (3, now, 0.0, 0.0), False, False)
        conn.commit()
    finally:
        conn.close()
    assert handled is False
    assert _row(db, 1) is None


def test_leaf_no_row_success_not_handled(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 2, now, None, False, False)
        conn.commit()
    finally:
        conn.close()
    assert handled is False
    assert _row(db, 2) is None


def test_leaf_stale_success_while_paused(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 3, failures=0, open_until=now + 900,
          last_failure_at=now)
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 3, now, (0, now, now + 900, 0.0),
            False, False)
    finally:
        conn.close()
    assert handled is True
    row = _row(db, 3)
    assert row is not None and row[2] > now


def test_leaf_stale_success_probe_outstanding(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 4, failures=0, open_until=now - 10,
          last_failure_at=now - 100, probe_until=now + 60)
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 4, now,
            (0, now - 100, now - 10, now + 60),
            False, False)
    finally:
        conn.close()
    assert handled is True
    assert _row(db, 4) is not None


def test_leaf_bypass_success_clears_paused(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 5, failures=0, open_until=now + 900,
          last_failure_at=now)
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 5, now, (0, now, now + 900, 0.0),
            False, True)
        conn.commit()
    finally:
        conn.close()
    assert handled is False
    assert _row(db, 5) is None


def test_leaf_claimed_success_clears_paused(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 6, failures=0, open_until=now + 900,
          last_failure_at=now, probe_until=now + 60)
    conn = _circuit_conn(db)
    try:
        handled = success._record_webhook_success(
            conn, 6, now, (0, now, now + 900, now + 60),
            True, False)
        conn.commit()
    finally:
        conn.close()
    assert handled is False
    assert _row(db, 6) is None


def test_end_to_end_success_clears_failures(tmp_path):
    db = str(tmp_path / "db.sqlite")
    for _ in range(3):
        record._note_webhook_outcome(db, 7, {"ok": False})
    assert _row(db, 7)[0] == 3
    record._note_webhook_outcome(db, 7, {"ok": True})
    assert _row(db, 7) is None


def test_end_to_end_stale_success_keeps_pause(tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 8, failures=0, open_until=now + 900,
          last_failure_at=now)
    key = (db, 8)
    with mirror._webhook_guard_lock:
        mirror._webhook_open_until[key] = (
            time.monotonic() + 900)
    record._note_webhook_outcome(db, 8, {"ok": True})
    row = _row(db, 8)
    assert row is not None and row[2] > now
    with mirror._webhook_guard_lock:
        # The stale return skips the mirror sync, so the
        # in-process pause survives too.
        assert key in mirror._webhook_open_until
        mirror._webhook_open_until.pop(key, None)


def test_resident_binding_patch_intercepts(monkeypatch,
                                          tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 9, failures=3, last_failure_at=now)
    calls = []

    def fake(conn, dataset_id, now_, row, claim, bypass):
        calls.append(dataset_id)
        return True

    monkeypatch.setattr(
        record, "_record_webhook_success", fake)
    record._note_webhook_outcome(db, 9, {"ok": True})
    assert calls == [9]
    # The fake claimed the outcome was handled, so the
    # row clear never ran.
    assert _row(db, 9) is not None


def test_leaf_rebind_does_not_govern(monkeypatch, tmp_path):
    db = str(tmp_path / "db.sqlite")
    now = time.time()
    _seed(db, 10, failures=3, last_failure_at=now)

    def fake(*args):
        raise AssertionError("leaf rebind must not govern")

    monkeypatch.setattr(
        success, "_record_webhook_success", fake)
    record._note_webhook_outcome(db, 10, {"ok": True})
    assert _row(db, 10) is None
