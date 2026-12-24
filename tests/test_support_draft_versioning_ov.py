"""Track OV pins: draft version bookkeeping leaf.

The version caps, the monotonic draft stamp, and the
discarded version cap moved from support_draft_parking.py
into support_draft_versioning.py. These pins hold the
re-export identity across the caller chain, the leaf's
isolation, pickle resolution both ways, and the stamp/cap
round trips against a real drafts table.
"""

import pickle
import sqlite3
import subprocess
import sys

import support_draft_parking as parking
import support_draft_versioning as leaf
import support_drafts as drafts
import support_routes as routes

MOVED = (
    "DRAFT_VERSION_CAP",
    "DRAFT_DISCARDED_CAP",
    "_next_draft_stamp",
    "_cap_discarded",
)

DDL = """
CREATE TABLE support_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_user_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    final INTEGER NOT NULL DEFAULT 0,
    corrects_note_id INTEGER,
    created_at TEXT NOT NULL,
    discarded_at TEXT,
    source TEXT
)
"""


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(DDL)
    return conn


def test_identity_across_chain():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(parking, name)
        assert getattr(leaf, name) is getattr(drafts, name)
        assert getattr(leaf, name) is getattr(routes, name)


def test_cap_values():
    assert leaf.DRAFT_VERSION_CAP == 5
    assert leaf.DRAFT_DISCARDED_CAP == 5


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import support_draft_versioning\n"
        "bad = [m for m in ('support_draft_parking',"
        " 'support_drafts', 'support_routes')"
        " if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=".",
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    payload = pickle.dumps(leaf._next_draft_stamp)
    assert pickle.loads(payload) is leaf._next_draft_stamp
    payload = pickle.dumps(leaf._cap_discarded)
    assert pickle.loads(payload) is leaf._cap_discarded


def test_old_path_pickle_resolves_through_reexport():
    for name in ("_next_draft_stamp", "_cap_discarded"):
        payload = (
            b"csupport_draft_parking\n" + name.encode() + b"\n."
        )
        assert pickle.loads(payload) is getattr(leaf, name)


def test_stamp_is_monotonic_for_same_group():
    conn = _conn()
    first = leaf._next_draft_stamp(conn, 1, 10, "reply")
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, created_at)"
        " VALUES (1, 10, 'reply', 'x', ?)",
        (first,),
    )
    second = leaf._next_draft_stamp(conn, 1, 10, "reply")
    assert second > first
    other = leaf._next_draft_stamp(conn, 2, 10, "reply")
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, created_at)"
        " VALUES (2, 10, 'reply', 'y', ?)",
        (other,),
    )
    assert leaf._next_draft_stamp(conn, 2, 10, "reply") > other


def test_cap_discarded_keeps_newest_within_cap():
    conn = _conn()
    total = leaf.DRAFT_DISCARDED_CAP + 3
    for i in range(total):
        conn.execute(
            "INSERT INTO support_drafts"
            " (operator_user_id, message_id, kind, body,"
            " created_at, discarded_at)"
            " VALUES (1, 10, 'reply', ?, ?, ?)",
            (f"body {i}", f"2026-01-01T00:00:0{i}+00:00",
             f"2026-01-02T00:00:0{i}+00:00"),
        )
    conn.execute(
        "INSERT INTO support_drafts"
        " (operator_user_id, message_id, kind, body, created_at)"
        " VALUES (1, 10, 'reply', 'live', '2026-01-03T00:00:00+00:00')"
    )
    leaf._cap_discarded(conn, 1, 10, "reply")
    rows = conn.execute(
        "SELECT body FROM support_drafts"
        " WHERE discarded_at IS NOT NULL ORDER BY discarded_at"
    ).fetchall()
    assert len(rows) == leaf.DRAFT_DISCARDED_CAP
    assert rows[0]["body"] == f"body {total - leaf.DRAFT_DISCARDED_CAP}"
    live = conn.execute(
        "SELECT COUNT(*) FROM support_drafts"
        " WHERE discarded_at IS NULL"
    ).fetchone()[0]
    assert live == 1


def test_parking_round_trip_uses_leaf_caps():
    conn = _conn()
    total = leaf.DRAFT_VERSION_CAP + 2
    for i in range(total):
        parking._save_draft(conn, 1, 10, "reply", f"version {i}")
    conn.commit()
    live = parking._draft_versions_left(conn, 1, 10, "reply")
    assert live == leaf.DRAFT_VERSION_CAP
    newest = conn.execute(
        "SELECT body FROM support_drafts"
        " WHERE discarded_at IS NULL"
        " ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()
    assert newest["body"] == f"version {total - 1}"
    discarded = conn.execute(
        "SELECT COUNT(*) FROM support_drafts"
        " WHERE discarded_at IS NOT NULL"
    ).fetchone()[0]
    assert discarded == total - leaf.DRAFT_VERSION_CAP
