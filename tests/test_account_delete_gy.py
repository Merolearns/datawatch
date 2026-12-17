"""Track GY pins: account and dataset deletion extracted from
account_export.py into account_delete.py, re-exported identically
so callers are unchanged.
"""

import subprocess
import sys

import account_delete
import account_export
import contracts
import store

MOVED = ("_delete_dataset_rows", "delete_account")

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(account_export, name) is getattr(
            account_delete, name)
        assert getattr(store, name) is getattr(account_delete, name)
    assert contracts._delete_dataset_rows is (
        account_delete._delete_dataset_rows)


def test_leaf_imports_without_account_export_or_store():
    code = (
        "import sys; import account_delete; "
        "assert 'account_export' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_delete_account_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    assert account_delete.delete_account(db, user_id) is True
    assert store.export_account(db, user_id) is None
    assert store.get_dataset(db, dataset_id) is None
    assert account_delete.delete_account(db, user_id) is False


def test_delete_dataset_rows_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    conn = store._connect(db)
    try:
        account_delete._delete_dataset_rows(conn, dataset_id)
        conn.commit()
    finally:
        conn.close()
    assert store.get_dataset(db, dataset_id) is None
    # The account itself survives a dataset-only deletion.
    assert store.export_account(db, user_id)["datasets_total"] == 0
