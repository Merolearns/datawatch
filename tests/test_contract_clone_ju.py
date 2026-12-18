"""Track JU pins: dataset clone and deletion in a leaf.

Dataset clone (including the idempotent create-token path) and
dataset deletion moved verbatim from contracts.py into the leaf
module contract_clone.py. contracts and store re-export every
moved name identically, so callers are unchanged. contract_clone
is canonical for patching these functions.
"""

import subprocess
import sys
from pathlib import Path

import contract_clone
import contracts
import store

MOVED_NAMES = [
    "_clone_payload", "clone_dataset", "clone_dataset_once",
    "delete_dataset",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 4
    for name in MOVED_NAMES:
        assert getattr(contracts, name) is getattr(contract_clone, name), name
        assert getattr(store, name) is getattr(contract_clone, name), name


def test_leaf_does_not_import_contracts_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import contract_clone; "
        "assert 'contracts' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_clone_and_delete_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    clone_id = contract_clone.clone_dataset(db, dataset_id, user_id)
    assert clone_id is not None and clone_id != dataset_id
    assert store.get_dataset(db, clone_id)["name"] == "Copy of orders"
    assert contract_clone.delete_dataset(db, clone_id, user_id)
    assert store.get_dataset(db, clone_id) is None
    other_id = store.create_user(db, "other", "hash")
    assert contract_clone.clone_dataset(db, dataset_id, other_id) is None
    assert not contract_clone.delete_dataset(db, dataset_id, other_id)
    assert store.get_dataset(db, dataset_id) is not None


def test_clone_once_replay_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    first_id, state = contract_clone.clone_dataset_once(
        db, dataset_id, user_id, None, "token-ju",
    )
    assert state == "created"
    assert first_id is not None and first_id != dataset_id
    replay_id, replay_state = contract_clone.clone_dataset_once(
        db, dataset_id, user_id, None, "token-ju",
    )
    assert replay_state == "replay"
    assert replay_id == first_id
