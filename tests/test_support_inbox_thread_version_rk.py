"""Track RK pins: thread version pair in support_inbox_thread_version.

The thread version stamp and stale-warning context moved from
support_inbox_core to the support_inbox_thread_version leaf.
These pins hold the re-export identity chain, the leaf as the
patch target for the version computation, and the version and
warning behavior on a real (minimal) database.
"""

import pickle
import sqlite3
import subprocess
import sys

import support_inbox
import support_inbox_core
import support_inbox_thread_version as leaf
import support_routes


def test_reexport_identity_core():
    assert support_inbox_core._thread_version is leaf._thread_version
    assert support_inbox_core._stale_warning is leaf._stale_warning


def test_reexport_identity_onward():
    assert support_inbox._thread_version is leaf._thread_version
    assert support_inbox._stale_warning is leaf._stale_warning
    assert support_routes._thread_version is leaf._thread_version
    assert support_routes._stale_warning is leaf._stale_warning


def test_module_home():
    assert leaf._thread_version.__module__ == "support_inbox_thread_version"
    assert leaf._stale_warning.__module__ == "support_inbox_thread_version"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_inbox_thread_version\n"
        "assert 'support_inbox_core' not in sys.modules\n"
        "assert 'support_inbox' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=".",
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    for fn in (leaf._thread_version, leaf._stale_warning):
        clone = pickle.loads(pickle.dumps(fn, protocol=2))
        assert clone is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in (b"_thread_version", b"_stale_warning"):
        blob = (b"\x80\x02csupport_inbox_core\n" + name + b"\nq\x00.")
        fn = pickle.loads(blob)
        assert fn is getattr(leaf, name.decode())


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE support_messages"
        " (id INTEGER PRIMARY KEY, subject TEXT,"
        " handled_at TEXT, closed_at TEXT);"
        "CREATE TABLE support_replies"
        " (id INTEGER PRIMARY KEY, message_id INTEGER,"
        " author TEXT, body TEXT, created_at TEXT,"
        " final INTEGER DEFAULT 0);"
        "CREATE TABLE support_notes"
        " (id INTEGER PRIMARY KEY, message_id INTEGER,"
        " author TEXT, body TEXT, created_at TEXT,"
        " corrects_note_id INTEGER);"
        "CREATE TABLE support_events"
        " (id INTEGER PRIMARY KEY, message_id INTEGER,"
        " event TEXT, actor TEXT, detail TEXT, created_at TEXT);"
    )
    conn.execute(
        "INSERT INTO support_messages VALUES"
        " (1, 'Printer broken', '2026-01-01T00:00:00', NULL)")
    conn.execute(
        "INSERT INTO support_replies VALUES"
        " (5, 1, 'operator', 'Looking into it',"
        " '2026-01-01T01:00:00', 0)")
    conn.execute(
        "INSERT INTO support_notes VALUES"
        " (3, 1, 'operator', 'Internal note',"
        " '2026-01-01T02:00:00', 2)")
    conn.execute(
        "INSERT INTO support_events VALUES"
        " (7, 1, 'opened', 'user', NULL, '2026-01-01T00:30:00')")
    return conn


def test_thread_version_missing_message_is_none():
    assert leaf._thread_version(_conn(), 999) is None


def test_thread_version_format_round_trip():
    conn = _conn()
    # reply 5, note 3, handled, open, event 7,
    # one link with target 2: 1 * 1000003 + 2.
    assert leaf._thread_version(conn, 1) == "5.3.1.0.7.1000005"


def test_stale_warning_no_version_is_none():
    conn = _conn()
    assert leaf._stale_warning(conn, 1, {}) is None


def test_stale_warning_current_version_is_none():
    conn = _conn()
    current = leaf._thread_version(conn, 1)
    form = {"thread_version": current}
    assert leaf._stale_warning(conn, 1, form) is None


def test_stale_warning_legacy_five_part_is_none():
    conn = _conn()
    current = leaf._thread_version(conn, 1)
    legacy = current.rsplit(".", 1)[0]
    assert legacy.count(".") == 4
    assert leaf._stale_warning(conn, 1, {"thread_version": legacy}) is None


def test_stale_warning_reports_new_activity():
    conn = _conn()
    warning = leaf._stale_warning(conn, 1, {"thread_version": "0.0.0.0.0.0"})
    assert warning is not None
    assert warning["subject"] == "Printer broken"
    assert warning["handled_at"] == "2026-01-01T00:00:00"
    assert warning["closed_at"] is None
    assert [r["body"] for r in warning["new_replies"]] == ["Looking into it"]
    assert [n["body"] for n in warning["new_notes"]] == ["Internal note"]
    assert [e["event"] for e in warning["new_events"]] == ["opened"]
    assert warning["current_version"] == leaf._thread_version(conn, 1)


def test_leaf_is_patch_target_for_warning(monkeypatch):
    conn = _conn()
    monkeypatch.setattr(leaf, "_thread_version", lambda c, m: "9.9.9.9.9.9")
    warning = leaf._stale_warning(conn, 1, {"thread_version": "0.0.0.0.0.0"})
    assert warning["current_version"] == "9.9.9.9.9.9"
    monkeypatch.undo()
    # Patching the old core namespace does not reach the warning,
    # which resolves the version inside the leaf.
    monkeypatch.setattr(
        support_inbox_core, "_thread_version", lambda c, m: "8.8.8.8.8.8")
    warning = leaf._stale_warning(conn, 1, {"thread_version": "0.0.0.0.0.0"})
    assert warning["current_version"] == "5.3.1.0.7.1000005"
