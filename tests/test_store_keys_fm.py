"""Track FM pins: api keys and share links in a leaf module.

The api key and share link storage moved verbatim from store.py
into the leaf module keys_share.py. store re-exports every moved
name identically, so callers are unchanged. keys_share is
canonical for patching internal calls.
"""

import subprocess
import sys
from pathlib import Path

import keys_share
import store

MOVED_NAMES = [
    "create_api_key", "list_api_keys", "revoke_api_key",
    "authenticate_api_key", "touch_api_key",
    "create_share_link", "list_share_links", "revoke_share_link",
    "get_active_share_link", "record_share_open",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}

RESULT = {
    "total_rows": 3,
    "score": 100.0,
    "checks_run": 3,
    "column_stats": {},
    "summary": {"errors": 0},
    "violations": [],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 10
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(keys_share, name), name


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import keys_share; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_api_key_round_trip(tmp_path):
    db = str(tmp_path / "fm.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    other_id = store.create_user(db, "other", "hash")

    key_id = store.create_api_key(db, user_id, "agent", "raw-key-123456")
    assert key_id is not None
    listed = store.list_api_keys(db, user_id)
    assert len(listed) == 1
    assert listed[0]["key_prefix"] == "raw-key-1234"
    assert "key_hash" not in listed[0]

    auth = store.authenticate_api_key(db, "raw-key-123456")
    assert auth == {"id": key_id, "user_id": user_id}
    assert store.authenticate_api_key(db, "wrong") is None
    assert store.authenticate_api_key(db, "") is None

    store.touch_api_key(db, key_id)
    assert store.list_api_keys(db, user_id)[0]["last_used_at"]

    # Active cap refuses without inserting.
    assert store.create_api_key(
        db, user_id, "second", "raw-key-2", max_active=1) is None
    assert len(store.list_api_keys(db, user_id)) == 1

    # Cross-user revoke does nothing; owner revoke kills auth.
    assert not store.revoke_api_key(db, key_id, other_id)
    assert store.authenticate_api_key(db, "raw-key-123456")
    assert store.revoke_api_key(db, key_id, user_id)
    assert store.authenticate_api_key(db, "raw-key-123456") is None


def test_share_link_round_trip(tmp_path):
    db = str(tmp_path / "fm.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    other_id = store.create_user(db, "other", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    run_id = store.save_run(db, dataset_id, "orders.csv", RESULT)

    link_id = store.create_share_link(
        db, run_id, "raw-token", "2999-01-01T00:00:00+00:00")
    listed = store.list_share_links(db, run_id)
    assert len(listed) == 1
    assert listed[0]["id"] == link_id
    assert listed[0]["open_count"] == 0

    active = store.get_active_share_link(db, "raw-token")
    assert active["id"] == link_id
    assert active["run_id"] == run_id
    assert store.get_active_share_link(db, "wrong") is None
    assert store.get_active_share_link(db, "") is None

    store.record_share_open(db, link_id)
    store.record_share_open(db, link_id)
    assert store.list_share_links(db, run_id)[0]["open_count"] == 2

    # Expired links never resolve or count opens.
    expired_id = store.create_share_link(
        db, run_id, "old-token", "2000-01-01T00:00:00+00:00")
    assert store.get_active_share_link(db, "old-token") is None
    store.record_share_open(db, expired_id)
    by_id = {row["id"]: row for row in store.list_share_links(db, run_id)}
    assert by_id[expired_id]["open_count"] == 0

    # Cross-user revoke does nothing; owner revoke kills the link.
    assert not store.revoke_share_link(db, link_id, run_id, other_id)
    assert store.get_active_share_link(db, "raw-token")
    assert store.revoke_share_link(db, link_id, run_id, user_id)
    assert store.get_active_share_link(db, "raw-token") is None
