"""Track LK pins: dataset pattern blocking in a leaf module.

The pattern guard flag set and read moved verbatim from
dataset_crud.py into dataset_pattern.py. dataset_crud
re-exports both names identically, so datasets and store keep
the same objects and callers are unchanged. dataset_pattern
is canonical for patching these names.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import dataset_crud
import dataset_pattern
import datasets
import store

MOVED_NAMES = ["set_pattern_blocked", "is_pattern_blocked"]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 2
    for name in MOVED_NAMES:
        leaf = getattr(dataset_pattern, name)
        assert getattr(dataset_crud, name) is leaf, name
        assert getattr(datasets, name) is leaf, name
        assert getattr(store, name) is leaf, name
    # The leaf shares the resident connection and audit helpers.
    assert dataset_pattern._connect is dataset_crud._connect
    assert dataset_pattern._audit is dataset_crud._audit


def test_leaf_does_not_import_dataset_crud_datasets_or_store():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import dataset_pattern; "
        "assert 'dataset_crud' not in sys.modules; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_pattern_block_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    assert store.is_pattern_blocked(db, dataset_id) is False
    assert store.is_pattern_blocked(db, 999) is False
    assert store.set_pattern_blocked(db, dataset_id, True) is True
    assert store.is_pattern_blocked(db, dataset_id) is True
    # Re-setting the same state changes nothing.
    assert store.set_pattern_blocked(db, dataset_id, True) is False
    # A stale contract version cannot clear the flag.
    version_id = store.get_dataset(db, dataset_id)[
        "current_contract_version_id"
    ]
    assert store.set_pattern_blocked(
        db, dataset_id, False, contract_version_id=version_id + 1
    ) is False
    assert store.is_pattern_blocked(db, dataset_id) is True
    # The current version clears it.
    assert store.set_pattern_blocked(
        db, dataset_id, False, contract_version_id=version_id
    ) is True
    assert store.is_pattern_blocked(db, dataset_id) is False


def test_moved_names_pickle_by_leaf_path():
    for name in MOVED_NAMES:
        func = getattr(dataset_pattern, name)
        assert pickle.loads(pickle.dumps(func)) is func, name
