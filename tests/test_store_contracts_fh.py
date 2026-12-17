"""Track FH pins: contract versions, clone, and delete in a leaf.

Contract updates with version history, warning allowed-value
suggestions, contract version listing, dataset clone (including
the idempotent create-token path), and dataset deletion moved
verbatim from store.py into the leaf module contracts.py. store
re-exports every moved name identically, so callers are unchanged.
contracts is canonical for patching these functions.
"""

import subprocess
import sys
from pathlib import Path

import contracts
import store

MOVED_NAMES = [
    "_column_diff", "update_dataset_contract",
    "warning_allowed_suggestions", "add_allowed_value",
    "list_contract_versions", "get_contract_version",
    "_clone_payload", "clone_dataset", "clone_dataset_once",
    "delete_dataset",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}

EDITED = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
        {"name": "total", "type": "number", "required": False},
    ],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 10
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(contracts, name), name


def test_leaf_does_not_import_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import contracts; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_contract_version_clone_delete_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    version = store.update_dataset_contract(
        db, dataset_id, user_id, "orders", EDITED,
    )
    assert version == 2
    versions = store.list_contract_versions(db, dataset_id, user_id)
    assert [v["version_no"] for v in versions] == [2, 1]
    first = store.get_contract_version(db, versions[1]["id"], user_id)
    assert first["version_no"] == 1
    # A no-op save creates no new version.
    assert store.update_dataset_contract(
        db, dataset_id, user_id, "orders", EDITED,
    ) == 2
    clone_id = store.clone_dataset(db, dataset_id, user_id)
    assert clone_id is not None and clone_id != dataset_id
    assert store.get_dataset(db, clone_id)["name"] == "Copy of orders"
    assert store.delete_dataset(db, clone_id, user_id)
    assert store.get_dataset(db, clone_id) is None
    # Another user cannot clone or delete what they do not own.
    other_id = store.create_user(db, "other", "hash")
    assert store.clone_dataset(db, dataset_id, other_id) is None
    assert not store.delete_dataset(db, dataset_id, other_id)


def test_column_diff_round_trip():
    diff = contracts._column_diff(
        CONTRACT["columns"], EDITED["columns"],
    )
    assert diff == {
        "columns_added": 1,
        "columns_removed": 0,
        "columns_changed": 0,
    }
