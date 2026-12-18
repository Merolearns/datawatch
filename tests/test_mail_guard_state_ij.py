"""Track IJ: mail guard state extraction pins."""

import subprocess
import sys

import mail_circuit
import mail_guard_state
import mailer

MOVED = [
    "CIRCUIT_DECAY_SECONDS",
    "CIRCUIT_FAILURES",
    "CIRCUIT_OPEN_SECONDS",
    "CIRCUIT_PROBE_SECONDS",
    "_circuit_conn",
    "_guard",
    "_guard_db_path",
    "_guard_lock",
    "set_db_path",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(mail_circuit, name) is getattr(
            mail_guard_state, name), name
        assert getattr(mailer, name) is getattr(
            mail_guard_state, name), name
    assert mail_guard_state.CIRCUIT_FAILURES == 5
    assert mail_guard_state.CIRCUIT_OPEN_SECONDS == 900
    assert mail_guard_state.CIRCUIT_DECAY_SECONDS == 3600
    assert mail_guard_state.CIRCUIT_PROBE_SECONDS == 60


def test_leaf_imports_without_mail_circuit():
    code = (
        "import sys; import mail_guard_state; "
        "assert 'mail_circuit' not in sys.modules; "
        "assert 'mailer' not in sys.modules; "
        "print(mail_guard_state._guard_db_path())"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "None"


def test_db_path_registration_round_trip(tmp_path):
    db = str(tmp_path / "mail.db")
    mailer.set_db_path(db)
    try:
        assert mail_guard_state._guard_db_path() == db
        assert mail_circuit._guard_db_path() == db
        conn = mail_guard_state._circuit_conn()
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table'")}
            assert "mail_circuit" in tables
            cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(mail_circuit)")}
            assert {"failures", "open_until",
                    "last_failure_at",
                    "probe_until"} <= cols
        finally:
            conn.close()
        mailer.set_db_path(":memory:")
        assert mail_guard_state._guard_db_path() is None
        assert mail_guard_state._circuit_conn() is None
    finally:
        mailer.set_db_path(None)


def test_old_schema_table_gains_columns(tmp_path):
    import sqlite3

    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE mail_circuit ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "failures INTEGER NOT NULL DEFAULT 0, "
        "open_until REAL NOT NULL DEFAULT 0)")
    conn.commit()
    conn.close()
    mailer.set_db_path(db)
    try:
        conn = mail_guard_state._circuit_conn()
        try:
            cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(mail_circuit)")}
            assert {"last_failure_at",
                    "probe_until"} <= cols
        finally:
            conn.close()
    finally:
        mailer.set_db_path(None)


def test_breaker_still_opens_through_resident(tmp_path):
    mailer.set_db_path(str(tmp_path / "mail.db"))
    try:
        mailer._reset_send_guards()
        assert mailer.circuit_state()["open"] is False
        for _ in range(mailer.CIRCUIT_FAILURES):
            mailer._record_outcome(False)
        assert mailer.circuit_state()["open"] is True
        assert mailer._circuit_blocked() is True
        assert mailer.reset_circuit(actor_user_id=1) is True
        assert mailer.circuit_state()["open"] is False
    finally:
        mailer._reset_send_guards()
        mailer.set_db_path(None)
