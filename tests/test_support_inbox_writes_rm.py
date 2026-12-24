"""Track RM pins: the support inbox write helpers.

The final-reply insert and the event recording moved from
support_inbox_core.py into support_inbox_writes.py.
support_inbox_core re-exports both names identically, and
support_inbox and support_routes re-export them onward.
Patch support_inbox_writes for the write bodies.
"""

import pickle
import sqlite3
import subprocess
import sys
from pathlib import Path

import support_inbox
import support_inbox_core
import support_inbox_writes
import support_routes

ROOT = Path(__file__).resolve().parent.parent
MOVED = ("_insert_final_reply", "_record_event")


def test_reexport_identity_core():
    for name in MOVED:
        assert getattr(support_inbox_core, name) is \
            getattr(support_inbox_writes, name)


def test_reexport_identity_onward():
    for name in MOVED:
        leaf = getattr(support_inbox_writes, name)
        assert getattr(support_inbox, name) is leaf
        assert getattr(support_routes, name) is leaf


def test_module_home():
    for name in MOVED:
        assert getattr(support_inbox_writes, name).__module__ == \
            "support_inbox_writes"


def test_collaborator_identity():
    assert support_inbox_writes._now is support_routes._now
    assert support_inbox_writes.redact_secrets is \
        support_routes.redact_secrets


def test_carry_clear_salt_stays_resident():
    assert support_inbox_core._carry_clear_salt.__module__ == \
        "support_inbox_core"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_inbox_writes\n"
        "assert 'support_inbox_core' not in sys.modules\n"
        "assert 'support_inbox' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT),
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(support_inbox_writes, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_pickle_old_path_resolves_through_reexport():
    for name in MOVED:
        data = ("csupport_inbox_core\n%s\np0\n." % name).encode()
        assert pickle.loads(data) is getattr(support_inbox_writes, name)


def test_patch_target_asymmetry(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        support_inbox_core, "_record_event", sentinel)
    assert support_inbox_writes._record_event is not sentinel
    monkeypatch.undo()
    monkeypatch.setattr(
        support_inbox_writes, "_record_event", sentinel)
    assert support_inbox_core._record_event is not sentinel


def _db():
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE support_messages"
        " (id INTEGER PRIMARY KEY, closed_at TEXT, handled_at TEXT)")
    conn.execute(
        "CREATE TABLE support_replies"
        " (message_id INTEGER, author TEXT, body TEXT,"
        " created_at TEXT, final INTEGER)")
    conn.execute(
        "CREATE TABLE support_events"
        " (message_id INTEGER, event TEXT, actor TEXT,"
        " detail TEXT, created_at TEXT)")
    conn.execute(
        "INSERT INTO support_messages (id) VALUES (1)")
    conn.execute(
        "INSERT INTO support_messages (id, closed_at)"
        " VALUES (2, '2026-01-01T00:00:00')")
    return conn


def test_record_event_round_trip():
    conn = _db()
    support_inbox_writes._record_event(
        conn, 1, "replied", "operator", "plain detail")
    support_inbox_writes._record_event(conn, 1, "closed", "operator")
    rows = conn.execute(
        "SELECT message_id, event, actor, detail, created_at"
        " FROM support_events ORDER BY rowid").fetchall()
    assert rows[0][:4] == (1, "replied", "operator", "plain detail")
    assert rows[0][4]
    assert rows[1][:4] == (1, "closed", "operator", None)


def test_record_event_redacts_detail():
    conn = _db()
    support_inbox_writes._record_event(
        conn, 1, "note", "operator", "see token-abcdefghijklm here")
    detail = conn.execute(
        "SELECT detail FROM support_events").fetchone()[0]
    assert "token-abcdefghijklm" not in detail
    assert "[redacted]" in detail


def test_insert_final_reply_round_trip():
    conn = _db()
    assert support_inbox_writes._insert_final_reply(
        conn, 1, "closing note") is True
    row = conn.execute(
        "SELECT author, body, final FROM support_replies"
        " WHERE message_id=1").fetchone()
    assert row == ("operator", "closing note", 1)
    closed_at, handled_at = conn.execute(
        "SELECT closed_at, handled_at FROM support_messages"
        " WHERE id=1").fetchone()
    assert closed_at and handled_at == closed_at


def test_insert_final_reply_second_refused():
    conn = _db()
    assert support_inbox_writes._insert_final_reply(
        conn, 1, "first") is True
    assert support_inbox_writes._insert_final_reply(
        conn, 1, "second") is False
    count = conn.execute(
        "SELECT COUNT(*) FROM support_replies"
        " WHERE message_id=1 AND final=1").fetchone()[0]
    assert count == 1


def test_insert_final_reply_closed_thread_refused():
    conn = _db()
    assert support_inbox_writes._insert_final_reply(
        conn, 2, "too late") is False
    count = conn.execute(
        "SELECT COUNT(*) FROM support_replies"
        " WHERE message_id=2").fetchone()[0]
    assert count == 0


def test_insert_final_reply_redacts_body():
    conn = _db()
    assert support_inbox_writes._insert_final_reply(
        conn, 1, "key token-abcdefghijklm inside") is True
    body = conn.execute(
        "SELECT body FROM support_replies"
        " WHERE message_id=1").fetchone()[0]
    assert "token-abcdefghijklm" not in body
    assert "[redacted]" in body
