"""Track EQ: support notes/reset-history split pins.

Operator notes and reset-history helpers moved verbatim
from support_routes.py into support_notes.py;
support_routes re-exports every moved name identically,
its _connect uses the canonical dbconn.connect, and
routes are unchanged.
"""

import dbconn
import pilot
import support_notes
import support_routes

MOVED = [
    "MAX_THREAD_NOTES", "RESET_HISTORY_PAGE_SIZE",
    "_notes", "_annotate_notes", "_admin_timezone",
    "_reset_entry", "_source_fallback_stats",
]


def test_moved_names_identical():
    assert len(MOVED) == 7
    for name in MOVED:
        assert getattr(support_routes, name) is \
            getattr(support_notes, name), name
    assert pilot.MAX_THREAD_NOTES == \
        support_notes.MAX_THREAD_NOTES


def test_connect_uses_canonical_factory():
    assert support_routes._canonical_connect is \
        dbconn.connect


def test_notes_round_trip_through_routes(tmp_path):
    db = str(tmp_path / "notes.db")
    conn = support_routes._connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS support_notes ("
        " id INTEGER PRIMARY KEY, message_id INTEGER,"
        " author TEXT, body TEXT, created_at TEXT,"
        " corrects_note_id INTEGER)")
    conn.execute(
        "INSERT INTO support_notes VALUES"
        " (1, 7, 'op', 'first', '2026-01-01', NULL),"
        " (2, 7, 'op', 'fixed', '2026-01-02', 1)")
    conn.commit()
    grouped = support_routes._notes(conn, [7, 8])
    assert [n["body"] for n in grouped[7]] == \
        ["first", "fixed"]
    assert grouped[8] == []
    support_routes._annotate_notes(grouped[7])
    assert grouped[7][0]["is_superseded"] is True
    assert grouped[7][1]["is_current"] is True
    conn.close()


def test_reset_stats_round_trip(tmp_path):
    db = str(tmp_path / "resets.db")
    conn = support_routes._connect(db)
    conn.execute(
        "CREATE TABLE audit_log (id INTEGER PRIMARY KEY,"
        " created_at TEXT, metadata_json TEXT,"
        " actor_user_id INTEGER, event_type TEXT)")
    conn.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY,"
        " username TEXT)")
    conn.commit()
    total, last, last_reset, last_total, history = \
        support_routes._source_fallback_stats(conn)
    assert (total, last, last_reset, last_total,
            history) == (0, "", "", None, [])
    entry = support_routes._reset_entry(
        "2026-01-01T09:00:00", '{"previous_total": 3}',
        None)
    assert entry["previous_total"] == 3
    assert entry["actor"] == "a former admin"
    conn.close()
