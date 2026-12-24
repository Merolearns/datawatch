"""Track PZ pins: the support draft discard and undo pair
lives in support_draft_discard, re-exported identically by
support_draft_parking and support_drafts, and the parking
patch seam for _cap_discarded and _next_draft_stamp still
governs the moved bodies.
"""

import inspect
import pickle
import sqlite3
import subprocess
import sys

import support_draft_discard as leaf
import support_draft_parking as parking
import support_drafts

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


def _park(conn, body):
    return parking._save_draft(conn, 1, 10, "reply", body)


def _draft_id(conn, body):
    return conn.execute(
        "SELECT id FROM support_drafts WHERE body=?",
        (body,)).fetchone()[0]


def test_reexport_identity():
    assert parking._discard_draft is leaf._discard_draft
    assert parking._undiscard_draft is leaf._undiscard_draft
    assert support_drafts._discard_draft is leaf._discard_draft
    assert support_drafts._undiscard_draft is leaf._undiscard_draft


def test_module_home_and_signatures():
    assert leaf._discard_draft.__module__ == "support_draft_discard"
    assert leaf._undiscard_draft.__module__ == "support_draft_discard"
    discard = inspect.signature(leaf._discard_draft)
    assert list(discard.parameters) == [
        "conn", "operator_user_id", "message_id", "kind",
        "draft_id"]
    assert discard.parameters["draft_id"].default is None
    undiscard = inspect.signature(leaf._undiscard_draft)
    assert list(undiscard.parameters) == [
        "conn", "operator_user_id", "message_id", "kind",
        "draft_id"]


def test_pickle_by_leaf_path_and_old_path():
    blob = pickle.dumps(leaf._discard_draft)
    assert pickle.loads(blob) is leaf._discard_draft
    old = b"csupport_draft_parking\n_discard_draft\n."
    assert pickle.loads(old) is leaf._discard_draft
    old = b"csupport_draft_parking\n_undiscard_draft\n."
    assert pickle.loads(old) is leaf._undiscard_draft


def test_leaf_resolves_collaborators_through_parking():
    assert leaf._parking is parking


def test_discard_undiscard_round_trip():
    conn = _conn()
    _park(conn, "v1")
    _park(conn, "v2")
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 2
    assert leaf._discard_draft(conn, 1, 10, "reply") is True
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 1
    restored, evicted, expired = leaf._undiscard_draft(
        conn, 1, 10, "reply", _draft_id(conn, "v2"))
    assert (restored, evicted, expired) == (True, 0, False)
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 2


def test_discard_by_id_and_missing():
    conn = _conn()
    _park(conn, "v1")
    _park(conn, "v2")
    assert leaf._discard_draft(
        conn, 1, 10, "reply", draft_id=_draft_id(conn, "v1")) is True
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 1
    assert leaf._discard_draft(conn, 1, 99, "reply") is False
    assert leaf._discard_draft(
        conn, 1, 10, "reply", draft_id=9999) is False


def test_undiscard_none_and_unknown():
    conn = _conn()
    assert leaf._undiscard_draft(conn, 1, 10, "reply", None) == (
        False, 0, False)
    assert leaf._undiscard_draft(conn, 1, 10, "reply", 4242) == (
        False, 0, False)


def test_undiscard_expired_deletes():
    conn = _conn()
    _park(conn, "v1")
    draft_id = _draft_id(conn, "v1")
    assert leaf._discard_draft(conn, 1, 10, "reply") is True
    conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE id=?",
        ("2000-01-01T00:00:00+00:00", draft_id))
    assert leaf._undiscard_draft(conn, 1, 10, "reply", draft_id) == (
        False, 0, True)
    assert conn.execute(
        "SELECT COUNT(*) FROM support_drafts").fetchone()[0] == 0


def test_undiscard_evicts_past_cap():
    conn = _conn()
    for i in range(5):
        _park(conn, "v%d" % i)
    first_id = _draft_id(conn, "v0")
    assert leaf._discard_draft(
        conn, 1, 10, "reply", draft_id=first_id) is True
    _park(conn, "v5")
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 5
    restored, evicted, expired = leaf._undiscard_draft(
        conn, 1, 10, "reply", first_id)
    assert (restored, evicted, expired) == (True, 1, False)
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 5


def test_parking_patch_seam_governs(monkeypatch):
    conn = _conn()
    _park(conn, "v1")
    calls = []
    original = parking._cap_discarded

    def recorder(c, uid, mid, kind):
        calls.append((uid, mid, kind))
        return original(c, uid, mid, kind)

    monkeypatch.setattr(parking, "_cap_discarded", recorder)
    assert leaf._discard_draft(conn, 1, 10, "reply") is True
    assert calls == [(1, 10, "reply")]


def test_parking_clock_patch_governs(monkeypatch):
    import datetime
    conn = _conn()
    _park(conn, "v1")
    fixed = datetime.datetime(2030, 5, 4, 3, 2, 1,
                              tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(parking, "_now", lambda: fixed)
    assert leaf._discard_draft(conn, 1, 10, "reply") is True
    row = conn.execute(
        "SELECT discarded_at FROM support_drafts").fetchone()
    assert row[0] == fixed.isoformat()


def test_parking_cap_patch_governs_undiscard(monkeypatch):
    conn = _conn()
    for i in range(5):
        _park(conn, "v%d" % i)
    first_id = _draft_id(conn, "v0")
    assert leaf._discard_draft(
        conn, 1, 10, "reply", draft_id=first_id) is True
    _park(conn, "v5")
    monkeypatch.setattr(parking, "DRAFT_VERSION_CAP", 4)
    restored, evicted, expired = leaf._undiscard_draft(
        conn, 1, 10, "reply", first_id)
    assert (restored, evicted, expired) == (True, 2, False)
    assert parking._draft_versions_left(conn, 1, 10, "reply") == 4


def test_parking_undo_window_patch_governs(monkeypatch):
    import datetime
    conn = _conn()
    _park(conn, "v1")
    draft_id = _draft_id(conn, "v1")
    assert leaf._discard_draft(conn, 1, 10, "reply") is True
    five_ago = (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(minutes=5)).isoformat()
    conn.execute(
        "UPDATE support_drafts SET discarded_at=?"
        " WHERE id=?", (five_ago, draft_id))
    monkeypatch.setattr(parking, "DRAFT_UNDO_MINUTES", 1)
    assert leaf._undiscard_draft(conn, 1, 10, "reply", draft_id) == (
        False, 0, True)


def test_leaf_first_import_order():
    code = (
        "import support_draft_discard as leaf\n"
        "import support_draft_parking as parking\n"
        "assert parking._discard_draft is leaf._discard_draft\n"
        "assert parking._undiscard_draft is leaf._undiscard_draft\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
