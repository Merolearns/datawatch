"""Track SR pins: displaced-text carry rescue leaf.

The carry rescue group (_park_displaced, _park_both_kinds,
_count_source_fallback, MAX_EXTRA_CARRY, DRAFT_SOURCE_CODES)
moved from support_drafts.py to support_draft_carry.py.
support_drafts re-exports every moved name by identity, so
existing callers are unchanged. These pins hold the identity
chain, the module home, the pickle path, and the behavior
round trips on a real database.
"""

import pickle
import subprocess
import sys

import pytest
from flask import Flask

import support_draft_carry
import support_draft_display
import support_draft_parking
import support_drafts
import support_routes
import support_schema

MOVED_FUNCS = ("_park_displaced", "_park_both_kinds",
               "_count_source_fallback")


def test_moved_names_reexported_by_identity():
    for name in MOVED_FUNCS:
        assert getattr(support_drafts, name) is getattr(
            support_draft_carry, name)
    assert support_drafts.MAX_EXTRA_CARRY is \
        support_draft_carry.MAX_EXTRA_CARRY
    assert support_drafts.DRAFT_SOURCE_CODES is \
        support_draft_carry.DRAFT_SOURCE_CODES


def test_moved_names_reach_support_routes_by_identity():
    for name in MOVED_FUNCS:
        assert getattr(support_routes, name) is getattr(
            support_draft_carry, name)
    assert support_routes.MAX_EXTRA_CARRY is \
        support_draft_carry.MAX_EXTRA_CARRY
    assert support_routes.DRAFT_SOURCE_CODES is \
        support_draft_carry.DRAFT_SOURCE_CODES


def test_moved_functions_module_home():
    for name in MOVED_FUNCS:
        assert getattr(support_draft_carry, name).__module__ == \
            "support_draft_carry"


def test_leaf_binds_the_same_collaborators():
    assert support_draft_carry.MAX_BODY is \
        support_draft_parking.MAX_BODY
    assert support_draft_carry._save_draft is \
        support_draft_parking._save_draft
    assert support_draft_carry.redact_secrets is \
        support_draft_parking.redact_secrets
    assert support_draft_carry._now is support_draft_display._now


def test_constants_keep_their_values():
    assert support_draft_carry.MAX_EXTRA_CARRY == 3
    assert support_draft_carry.DRAFT_SOURCE_CODES == frozenset(
        ("main", "discarded", "older", "preserve", "other"))


def test_pickle_by_leaf_path_round_trips():
    for name in MOVED_FUNCS:
        fn = getattr(support_draft_carry, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def test_pickle_via_reexport_resolves_to_leaf_function():
    restored = pickle.loads(pickle.dumps(
        support_drafts._park_both_kinds, protocol=2))
    assert restored is support_draft_carry._park_both_kinds


def test_leaf_imports_without_the_facade():
    import pathlib
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    code = (
        "import sys\n"
        "import support_draft_carry\n"
        "assert 'support_drafts' not in sys.modules\n"
        "assert 'support_routes' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, cwd=root)
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


@pytest.fixture()
def conn(tmp_path):
    connection = support_schema._connect(
        str(tmp_path / "support.db"))
    yield connection
    connection.close()


def test_park_displaced_round_trip(conn):
    state, _ = support_draft_carry._park_displaced(
        conn, 7, 42, "reply", "draft text one")
    assert state == "parked"
    state, evicted = support_draft_carry._park_displaced(
        conn, 7, 42, "reply", "draft text one")
    assert (state, evicted) == ("kept", 0)
    state, evicted = support_draft_carry._park_displaced(
        conn, 7, 42, "reply", "   ")
    assert (state, evicted) == (None, 0)
    rows = conn.execute(
        "SELECT body FROM support_drafts"
        " WHERE operator_user_id=7 AND message_id=42"
        " AND kind='reply' AND discarded_at IS NULL").fetchall()
    assert [r[0] for r in rows] == ["draft text one"]


def test_park_displaced_notes_also_found_source(conn):
    support_draft_carry._park_displaced(
        conn, 7, 42, "reply", "shared text")
    state, _ = support_draft_carry._park_displaced(
        conn, 7, 42, "reply", "shared text", source="preserve")
    assert state == "kept"
    source = conn.execute(
        "SELECT source FROM support_drafts"
        " WHERE operator_user_id=7 AND message_id=42"
        " AND kind='reply'").fetchone()[0]
    assert source == "also-preserve"


def test_count_source_fallback_round_trip(conn):
    support_draft_carry._count_source_fallback(conn)
    support_draft_carry._count_source_fallback(conn)
    total = conn.execute(
        "SELECT total FROM support_source_fallback_counter"
        " WHERE id=1").fetchone()[0]
    assert total == 2


def test_park_both_kinds_round_trip(conn):
    app = Flask(__name__)
    with app.test_request_context(
            method="POST",
            data={"current_body": "reply in progress",
                  "other_body": ""}):
        displaced, already, evicted, extra = \
            support_draft_carry._park_both_kinds(
                conn, 7, 42, "reply")
    assert displaced == "reply"
    assert already is None
    assert extra == 0
    rows = conn.execute(
        "SELECT kind, body FROM support_drafts"
        " WHERE operator_user_id=7 AND message_id=42"
        " AND discarded_at IS NULL").fetchall()
    assert [(r[0], r[1]) for r in rows] == [
        ("reply", "reply in progress")]
    # Second submit of the same text keeps instead of parking.
    with app.test_request_context(
            method="POST",
            data={"current_body": "reply in progress",
                  "other_body": ""}):
        displaced, already, evicted, extra = \
            support_draft_carry._park_both_kinds(
                conn, 7, 42, "reply")
    assert displaced is None
    assert already == "reply"
