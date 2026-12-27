"""Track UT pins: the dataset create group lives in dataset_create.

The leaf resolves every collaborator through the dataset_crud
module object at call time, so the quota helpers datasets wires
into dataset_crud, and every patch seam on dataset_crud, govern
the create bodies exactly as before the move.
"""

import os
import pickle
import subprocess
import sys

import dataset_create
import dataset_crud
import datasets
import store

CONTRACT = {
    "columns": [
        {"name": "email", "type": "string", "required": True},
        {"name": "amount", "type": "number"},
    ]
}


def _db(tmp_path):
    db = str(tmp_path / "ut.db")
    store.init_db(db)
    uid = store.create_user(db, "utuser", "ut@example.com", "hash")
    return db, uid


def test_identity_at_crud_hop():
    assert dataset_crud.create_dataset is dataset_create.create_dataset
    assert dataset_crud.create_dataset_once is dataset_create.create_dataset_once
    assert dataset_crud._insert_dataset is dataset_create._insert_dataset


def test_identity_at_datasets_and_store_hops():
    assert datasets.create_dataset is dataset_create.create_dataset
    assert datasets.create_dataset_once is dataset_create.create_dataset_once
    assert datasets._insert_dataset is dataset_create._insert_dataset
    assert store.create_dataset is dataset_create.create_dataset


def test_module_home_is_leaf():
    assert dataset_create.create_dataset.__module__ == "dataset_create"
    assert dataset_create.create_dataset_once.__module__ == "dataset_create"
    assert dataset_create._insert_dataset.__module__ == "dataset_create"


def test_save_run_stays_resident_on_dataset_crud():
    assert dataset_crud.save_run.__module__ == "dataset_crud"
    assert dataset_crud.save_run is not dataset_create.__dict__.get("save_run")


def test_wired_quota_helpers_keep_identity():
    assert dataset_crud._check_dataset_quota is datasets._check_dataset_quota
    assert dataset_crud._check_run_quota is datasets._check_run_quota
    assert dataset_crud._personal_workspace_id is datasets._personal_workspace_id


def test_leaf_import_loads_neither_datasets_nor_store():
    code = (
        "import sys\n"
        "import dataset_create\n"
        "assert 'datasets' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True,
                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_both_import_orders_in_subprocesses():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    leaf_first = (
        "import dataset_create, dataset_crud\n"
        "assert dataset_crud.create_dataset is dataset_create.create_dataset\n"
    )
    crud_first = (
        "import dataset_crud, dataset_create\n"
        "assert dataset_crud.create_dataset is dataset_create.create_dataset\n"
    )
    subprocess.run([sys.executable, "-c", leaf_first], check=True, cwd=root)
    subprocess.run([sys.executable, "-c", crud_first], check=True, cwd=root)


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(dataset_create.create_dataset, protocol=2)
    assert pickle.loads(blob) is dataset_create.create_dataset
    blob = pickle.dumps(dataset_create.create_dataset_once, protocol=2)
    assert pickle.loads(blob) is dataset_create.create_dataset_once


def test_old_path_pickle_resolves_via_reexport():
    # In a disposable subprocess, retag the function with its pre-UT
    # module home and pickle it with the standard API at protocol 2;
    # a fresh process must resolve that path through the dataset_crud
    # re-export back to the same object.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    make = (
        "import pickle, dataset_create\n"
        "dataset_create.create_dataset.__module__ = 'dataset_crud'\n"
        "open('oldpath.pkl', 'wb').write("
        "pickle.dumps(dataset_create.create_dataset, protocol=2))\n"
    )
    load = (
        "import pickle, dataset_create, dataset_crud\n"
        "fn = pickle.loads(open('oldpath.pkl', 'rb').read())\n"
        "assert fn is dataset_crud.create_dataset\n"
        "assert fn is dataset_create.create_dataset\n"
    )
    scratch = os.path.join(root, ".tmp-ut-pickle")
    os.makedirs(scratch, exist_ok=True)
    try:
        subprocess.run([sys.executable, "-c", make], check=True, cwd=scratch,
                       env={**os.environ, "PYTHONPATH": root})
        subprocess.run([sys.executable, "-c", load], check=True, cwd=scratch,
                       env={**os.environ, "PYTHONPATH": root})
    finally:
        pkl = os.path.join(scratch, "oldpath.pkl")
        if os.path.exists(pkl):
            os.remove(pkl)
        os.rmdir(scratch)


def test_create_dataset_round_trip(tmp_path):
    db, uid = _db(tmp_path)
    dataset_id = dataset_crud.create_dataset(db, uid, "Alpha", CONTRACT)
    assert dataset_id == 1
    got = dataset_crud.get_dataset(db, dataset_id)
    assert got["name"] == "Alpha"


def test_create_dataset_once_states(tmp_path):
    db, uid = _db(tmp_path)
    first, state = dataset_crud.create_dataset_once(
        db, uid, "Beta", CONTRACT, token="tok-ut")
    assert state == "created"
    again, state = dataset_crud.create_dataset_once(
        db, uid, "Beta", CONTRACT, token="tok-ut")
    assert (again, state) == (first, "replay")
    edited, state = dataset_crud.create_dataset_once(
        db, uid, "Beta edited", CONTRACT, token="tok-ut")
    assert (edited, state) == (first, "mismatch")
    store.delete_dataset(db, first, uid)
    gone, state = dataset_crud.create_dataset_once(
        db, uid, "Beta", CONTRACT, token="tok-ut")
    assert (gone, state) == (first, "gone")


def test_create_dataset_once_without_token_creates(tmp_path):
    db, uid = _db(tmp_path)
    dataset_id, state = dataset_crud.create_dataset_once(
        db, uid, "NoToken", CONTRACT, token=None)
    assert state == "created"
    assert dataset_crud.get_dataset(db, dataset_id)["name"] == "NoToken"


def test_dataset_quota_patch_on_crud_governs_leaf(tmp_path, monkeypatch):
    db, uid = _db(tmp_path)

    def blocked(conn, user_id):
        raise ValueError("dataset quota reached")

    monkeypatch.setattr(dataset_crud, "_check_dataset_quota", blocked)
    try:
        dataset_crud.create_dataset(db, uid, "Blocked", CONTRACT)
    except ValueError as exc:
        assert "quota" in str(exc)
    else:
        raise AssertionError("quota patch on dataset_crud did not govern")
    assert dataset_crud.list_datasets(db, uid) == []


def test_utc_now_patch_on_crud_governs_leaf(tmp_path, monkeypatch):
    db, uid = _db(tmp_path)
    monkeypatch.setattr(
        dataset_crud, "_utc_now", lambda: "2030-05-06T07:08:09+00:00")
    dataset_id = dataset_crud.create_dataset(db, uid, "Stamped", CONTRACT)
    got = dataset_crud.get_dataset(db, dataset_id)
    assert got["created_at"] == "2030-05-06T07:08:09+00:00"


def test_insert_dataset_patch_on_crud_governs_create(tmp_path, monkeypatch):
    db, uid = _db(tmp_path)
    calls = []
    real = dataset_create._insert_dataset

    def spy(conn, user_id, name, contract, actor_user_id, event_type, **kw):
        calls.append(name)
        return real(conn, user_id, name, contract, actor_user_id,
                    event_type, **kw)

    monkeypatch.setattr(dataset_crud, "_insert_dataset", spy)
    dataset_crud.create_dataset(db, uid, "Spied", CONTRACT)
    assert calls == ["Spied"]


def test_leaf_rebind_does_not_rebind_crud(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(dataset_create, "create_dataset", sentinel)
    assert dataset_create.create_dataset is sentinel
    assert dataset_crud.create_dataset is not sentinel


def test_unwired_helpers_fail_closed_without_datasets():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import dataset_crud\n"
        "contract = {'columns': [{'name': 'email', 'type': 'string'}]}\n"
        "try:\n"
        "    dataset_crud.create_dataset('nowhere.db', 1, 'X', contract)\n"
        "except RuntimeError as exc:\n"
        "    assert 'wired by datasets' in str(exc)\n"
        "else:\n"
        "    raise SystemExit('expected the unwired RuntimeError')\n"
    )
    scratch = os.path.join(root, ".tmp-ut-unwired")
    os.makedirs(scratch, exist_ok=True)
    try:
        subprocess.run([sys.executable, "-c", code], check=True, cwd=scratch,
                       env={**os.environ, "PYTHONPATH": root})
    finally:
        stray = os.path.join(scratch, "nowhere.db")
        if os.path.exists(stray):
            os.remove(stray)
        os.rmdir(scratch)
