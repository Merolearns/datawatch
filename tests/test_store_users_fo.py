"""Track FO pins: users, settings, and ingest replay in a leaf module.

The user, dataset settings, and ingest replay storage moved
verbatim from store.py into the leaf module users_settings.py.
store re-exports every moved name identically, so callers are
unchanged. users_settings is canonical for patching internal
calls.
"""

import subprocess
import sys
from pathlib import Path

import store
import users_settings

MOVED_NAMES = [
    "normalize_identity", "create_user", "get_user", "get_user_by_id",
    "set_retention", "update_password_hash", "change_password",
    "get_personal_workspace", "SETTINGS_FIELDS",
    "get_dataset_settings", "upsert_dataset_settings",
    "list_freshness_settings", "usage_counts", "get_ingest_replay",
    "save_ingest_replay", "source_url_host", "bound_source_header",
]


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 17
    for name in MOVED_NAMES:
        if name == "create_user":
            # conftest wraps store.create_user to record beta
            # acceptance; the leaf function is the wrapped original.
            assert getattr(store, name)._beta_accept_wrap is True
            continue
        assert getattr(store, name) is getattr(users_settings, name), name
    assert "source_url" in store.SETTINGS_FIELDS


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import users_settings; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_user_round_trip(tmp_path):
    db = str(tmp_path / "fo.db")
    store.init_db(db)
    user_id = store.create_user(db, "  Alice  ", "hash-one")
    assert store.get_user(db, "ALICE")["id"] == user_id
    assert store.get_user_by_id(db, user_id)["username"] == "alice"
    assert store.normalize_identity("  Alice  ") == "alice"
    workspace = store.get_personal_workspace(db, user_id)
    assert workspace is not None
    version = store.change_password(db, user_id, "hash-two")
    assert version >= 1
    assert store.get_user_by_id(db, user_id)["password_hash"] == "hash-two"
    counts = store.usage_counts(db, user_id)
    assert counts["datasets"] == 0
    assert counts["quota_datasets"] > 0


def test_settings_and_ingest_replay_round_trip(tmp_path):
    db = str(tmp_path / "fo2.db")
    store.init_db(db)
    user_id = store.create_user(db, "bob", "hash")
    dataset_id = store.create_dataset(
        db, user_id, "orders",
        {"name": "orders", "columns": [
            {"name": "order_id", "type": "integer", "required": True},
        ]},
    )
    store.upsert_dataset_settings(
        db, dataset_id,
        {"source_url": "https://example.com/feed.csv",
         "freshness_time": "09:00"},
    )
    settings = store.get_dataset_settings(db, dataset_id)
    assert settings["source_url"] == "https://example.com/feed.csv"
    assert settings["freshness_time"] == "09:00"
    assert any(
        row["dataset_id"] == dataset_id
        for row in store.list_freshness_settings(db)
    )
    assert store.source_url_host(settings["source_url"]) == "example.com"
    scope = (user_id, dataset_id, "key-1")
    assert store.get_ingest_replay(db, scope) is None
    run_id = store.save_run(
        db, dataset_id, "f.csv",
        {"total_rows": 1, "score": 100.0, "checks_run": 1,
         "column_stats": {}, "summary": {"errors": 0},
         "violations": []},
        source="manual",
    )
    with store._connect(db) as conn:
        store.save_ingest_replay(
            conn, scope, run_id, {"ok": True}, "payload-hash",
        )
    replay = store.get_ingest_replay(db, scope)
    assert replay is not None
