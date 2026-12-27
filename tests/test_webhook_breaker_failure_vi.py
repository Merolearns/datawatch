"""Track VI pins: the webhook circuit breaker failure
phase lives in webhook_breaker_failure.

The failure half of _note_webhook_outcome (already
paused and stale generation refusals, the half-open
probe reopen, and decayed failure counting) moved into
the leaf; webhook_breaker_outcome_record binds it and
calls it at the exact original position. The leaf
resolves the breaker constants, the mirror state, the
guard lock, the logger, and the time module through
the resident module object at call time, so the
resident patch surface governs the leaf body exactly
as it governed the inline original.
"""

import pickle
import subprocess
import sys
import time

import webhook_breaker_failure as leaf
import webhook_breaker_mirror as mirror
import webhook_breaker_outcome as outcome
import webhook_breaker_outcome_record as record


def _row(db, dataset_id):
    conn = record._circuit_conn(db)
    try:
        return conn.execute(
            "SELECT failures, last_failure_at, open_until, "
            "probe_until FROM webhook_circuit "
            "WHERE dataset_id = ?", (dataset_id,)).fetchone()
    finally:
        conn.close()


def _seed(db, dataset_id, failures=0, last_age=None,
          open_in=None, probe_in=None):
    now = time.time()
    conn = record._circuit_conn(db)
    try:
        conn.execute(
            "INSERT INTO webhook_circuit (dataset_id, "
            "failures, last_failure_at, open_until, "
            "probe_until) VALUES (?, ?, ?, ?, ?)",
            (dataset_id, failures,
             0 if last_age is None else now - last_age,
             0 if open_in is None else now + open_in,
             0 if probe_in is None else now + probe_in))
        conn.commit()
        return conn.execute(
            "SELECT failures, last_failure_at, open_until, "
            "probe_until FROM webhook_circuit "
            "WHERE dataset_id = ?", (dataset_id,)).fetchone()
    finally:
        conn.close()


def test_resident_binds_leaf_function():
    assert record._record_webhook_failure is (
        leaf._record_webhook_failure)


def test_leaf_module_home():
    assert leaf._record_webhook_failure.__module__ == (
        "webhook_breaker_failure")


def test_outcome_identity_chain_unchanged():
    assert outcome._note_webhook_outcome is (
        record._note_webhook_outcome)
    assert record._note_webhook_outcome.__module__ == (
        "webhook_breaker_outcome_record")


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import webhook_breaker_failure\n"
        "for name in ('webhook_breaker', 'webhook_guards', "
        "'store', 'app', 'monitor'):\n"
        "    assert name not in sys.modules, name\n"
        "assert 'webhook_breaker_outcome_record' in sys.modules\n"
        "print('ok')\n")
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_import_orders_subprocess():
    for first in ("webhook_breaker_failure",
                  "webhook_breaker_outcome_record"):
        code = (
            f"import {first}\n"
            "import webhook_breaker_failure as leaf\n"
            "import webhook_breaker_outcome_record as record\n"
            "assert record._record_webhook_failure is "
            "leaf._record_webhook_failure\n"
            "print('ok')\n")
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            text=True)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(leaf._record_webhook_failure, protocol=2)
    assert pickle.loads(blob) is leaf._record_webhook_failure


def test_pickle_resident_function_path_unchanged():
    blob = pickle.dumps(record._note_webhook_outcome, protocol=2)
    assert pickle.loads(blob) is record._note_webhook_outcome


def test_leaf_counts_first_failure(tmp_path):
    db = str(tmp_path / "circuit.db")
    conn = record._circuit_conn(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        handled, opened, failures = leaf._record_webhook_failure(
            conn, db, 21, (db, 21), time.time(), None, False,
            False)
        assert (handled, opened, failures) == (False, False, 1)
        conn.commit()
    finally:
        conn.close()
    row = _row(db, 21)
    assert row[0] == 1
    assert row[2] == 0


def test_leaf_threshold_open_falls_through(tmp_path):
    db = str(tmp_path / "circuit.db")
    row = _seed(db, 22, failures=4, last_age=60)
    conn = record._circuit_conn(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        handled, opened, failures = leaf._record_webhook_failure(
            conn, db, 22, (db, 22), time.time(), row, False,
            False)
        assert (handled, opened, failures) == (False, True, 5)
        conn.commit()
    finally:
        conn.close()
    stored = _row(db, 22)
    assert stored[0] == 0
    assert stored[2] > time.time()


def test_leaf_already_paused_is_handled(tmp_path):
    db = str(tmp_path / "circuit.db")
    row = _seed(db, 23, failures=0, last_age=30, open_in=600)
    conn = record._circuit_conn(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        handled, opened, failures = leaf._record_webhook_failure(
            conn, db, 23, (db, 23), time.time(), row, False,
            False)
        assert (handled, opened, failures) == (True, False, None)
    finally:
        conn.close()
    stored = _row(db, 23)
    assert stored[2] == row[2]
    assert stored[1] >= row[1]


def test_leaf_stale_failure_is_handled(tmp_path):
    db = str(tmp_path / "circuit.db")
    row = _seed(db, 24, failures=0, last_age=1000,
                open_in=-500, probe_in=300)
    conn = record._circuit_conn(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        handled, opened, failures = leaf._record_webhook_failure(
            conn, db, 24, (db, 24), time.time(), row, False,
            False)
        assert (handled, opened, failures) == (True, False, None)
    finally:
        conn.close()
    assert _row(db, 24) == row


def test_leaf_probe_failure_reopens(tmp_path):
    db = str(tmp_path / "circuit.db")
    row = _seed(db, 25, failures=0, last_age=1000,
                open_in=-500, probe_in=300)
    conn = record._circuit_conn(db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        handled, opened, failures = leaf._record_webhook_failure(
            conn, db, 25, (db, 25), time.time(), row, True,
            False)
        assert (handled, opened, failures) == (True, True, None)
    finally:
        conn.close()
    stored = _row(db, 25)
    assert stored[0] == 0
    assert stored[2] > time.time() + 800
    assert stored[3] == 0
    key = (db, 25)
    assert key in mirror._webhook_open_until
    mirror._webhook_open_until.pop(key, None)


def test_bypass_failure_reopens(tmp_path):
    db = str(tmp_path / "circuit.db")
    _seed(db, 31, failures=0, last_age=1000, open_in=-500,
          probe_in=300)
    record._note_webhook_outcome(db, 31, {"ok": False},
                                 bypass=True)
    stored = _row(db, 31)
    assert stored[0] == 0
    assert stored[2] > time.time() + 800
    assert stored[3] == 0
    mirror._webhook_open_until.pop((db, 31), None)


def test_mirror_claim_failure_reopens(tmp_path):
    db = str(tmp_path / "circuit.db")
    _seed(db, 32, failures=0, last_age=1000, open_in=-500)
    record._note_webhook_outcome(
        db, 32, {"ok": False}, probe_claim=("mirror", 0))
    stored = _row(db, 32)
    assert stored[0] == 0
    assert stored[2] > time.time() + 800
    mirror._webhook_open_until.pop((db, 32), None)


def test_wrong_claim_failure_refused(tmp_path):
    db = str(tmp_path / "circuit.db")
    row = _seed(db, 33, failures=0, last_age=1000,
                open_in=-500, probe_in=300)
    record._note_webhook_outcome(
        db, 33, {"ok": False}, probe_claim=("db", 12345.0))
    assert _row(db, 33) == row


def test_decay_boundary_exact(tmp_path):
    db = str(tmp_path / "circuit.db")
    now = time.time()
    decay = mirror.WEBHOOK_CIRCUIT_DECAY_SECONDS
    for dataset_id, age, expected in (
            (34, decay, 3), (35, decay + 1, 1)):
        conn = record._circuit_conn(db)
        try:
            conn.execute(
                "INSERT INTO webhook_circuit (dataset_id, "
                "failures, last_failure_at, open_until, "
                "probe_until) VALUES (?, 2, ?, 0, 0)",
                (dataset_id, now - age))
            conn.commit()
            row = conn.execute(
                "SELECT failures, last_failure_at, "
                "open_until, probe_until FROM "
                "webhook_circuit WHERE dataset_id = ?",
                (dataset_id,)).fetchone()
            conn.execute("BEGIN IMMEDIATE")
            handled, opened, failures = (
                leaf._record_webhook_failure(
                    conn, db, dataset_id, (db, dataset_id),
                    now, row, False, False))
            assert (handled, opened) == (False, False)
            assert failures == expected
            conn.commit()
        finally:
            conn.close()
        mirror._webhook_failures.pop((db, dataset_id), None)


def test_end_to_end_threshold_through_resident(tmp_path):
    db = str(tmp_path / "circuit.db")
    for _ in range(mirror.WEBHOOK_CIRCUIT_FAILURES - 1):
        record._note_webhook_outcome(db, 26, {"ok": False})
    assert _row(db, 26)[0] == (
        mirror.WEBHOOK_CIRCUIT_FAILURES - 1)
    record._note_webhook_outcome(db, 26, {"ok": False})
    stored = _row(db, 26)
    assert stored[0] == 0
    assert stored[2] > time.time()
    key = (db, 26)
    assert key in mirror._webhook_open_until
    mirror._webhook_open_until.pop(key, None)
    mirror._webhook_failures.pop(key, None)


def test_resident_constant_patch_governs_leaf(monkeypatch,
                                              tmp_path):
    db = str(tmp_path / "circuit.db")
    monkeypatch.setattr(record, "WEBHOOK_CIRCUIT_FAILURES", 2)
    record._note_webhook_outcome(db, 27, {"ok": False})
    assert _row(db, 27)[2] == 0
    record._note_webhook_outcome(db, 27, {"ok": False})
    assert _row(db, 27)[2] > time.time()
    key = (db, 27)
    mirror._webhook_open_until.pop(key, None)
    mirror._webhook_failures.pop(key, None)


def test_outcome_constant_patch_does_not_govern(monkeypatch,
                                                tmp_path):
    db = str(tmp_path / "circuit.db")
    monkeypatch.setattr(outcome, "WEBHOOK_CIRCUIT_FAILURES", 1)
    record._note_webhook_outcome(db, 28, {"ok": False})
    row = _row(db, 28)
    assert row[0] == 1
    assert row[2] == 0
    mirror._webhook_failures.pop((db, 28), None)


def test_resident_binding_patch_intercepts(monkeypatch,
                                           tmp_path):
    db = str(tmp_path / "circuit.db")
    calls = []

    def fake(conn, db_path, dataset_id, key, now, row,
             claim_matches, bypass):
        calls.append(dataset_id)
        return (True, False, None)

    monkeypatch.setattr(record, "_record_webhook_failure", fake)
    record._note_webhook_outcome(db, 29, {"ok": False})
    assert calls == [29]
    assert _row(db, 29) is None


def test_leaf_rebind_does_not_govern_resident(monkeypatch,
                                              tmp_path):
    db = str(tmp_path / "circuit.db")

    def fake(*args):
        raise AssertionError("leaf rebind must not govern")

    monkeypatch.setattr(leaf, "_record_webhook_failure", fake)
    record._note_webhook_outcome(db, 30, {"ok": False})
    assert _row(db, 30)[0] == 1
    mirror._webhook_failures.pop((db, 30), None)
