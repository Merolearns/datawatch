"""Track LI pins: username normalization backfill in a leaf.

The backfill moved verbatim from store_init.py into
store_init_usernames.py. store_init (and store through it)
re-export the moved name identically, so callers are unchanged.
store_init_usernames is canonical for patching internal calls.
"""

import subprocess
import sys
from pathlib import Path

import store
import store_init
import store_init_usernames


def test_moved_name_reexported_identically():
    assert (
        store_init._normalize_existing_usernames
        is store_init_usernames._normalize_existing_usernames
    )
    assert (
        store._normalize_existing_usernames
        is store_init_usernames._normalize_existing_usernames
    )
    assert store_init_usernames.log is store_init.log
    assert store_init_usernames.log.name == "store"


def test_leaf_does_not_import_store_init():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys\n"
        "import store_init_usernames\n"
        "assert 'store_init' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root,
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def _users_db(tmp_path, rows):
    db = str(tmp_path / "users.db")
    store.init_db(db)
    with store._connect(db) as conn:
        conn.execute("DELETE FROM users")
        for user_id, username in rows:
            conn.execute(
                "INSERT INTO users (id, username, password_hash,"
                " created_at) VALUES (?, ?, 'x', '2026-01-01')",
                (user_id, username),
            )
    return db


def test_normalize_round_trip(tmp_path):
    db = _users_db(tmp_path, [(1, "Alice"), (2, "bob")])
    with store._connect(db) as conn:
        report = store_init._normalize_existing_usernames(conn)
        names = {
            row["id"]: row["username"]
            for row in conn.execute("SELECT id, username FROM users")
        }
    assert report == {"normalized": 1, "renamed": []}
    assert names == {1: "alice", 2: "bob"}


def test_normalize_collision_round_trip(tmp_path):
    db = _users_db(tmp_path, [(1, "Alice"), (2, "ALICE")])
    with store._connect(db) as conn:
        report = store_init._normalize_existing_usernames(conn)
        names = {
            row["id"]: row["username"]
            for row in conn.execute("SELECT id, username FROM users")
        }
        again = store_init._normalize_existing_usernames(conn)
    assert report["normalized"] == 1
    assert report["renamed"] == [(2, "ALICE", "alice~2")]
    assert names == {1: "alice", 2: "alice~2"}
    assert again == {"normalized": 0, "renamed": []}
