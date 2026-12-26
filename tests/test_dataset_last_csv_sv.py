"""Pin tests for the dataset_last_csv leaf (track SV).

The last-file storage pair (set_last_csv, get_last_csv) moved
from dataset_crud.py into dataset_last_csv.py. dataset_crud
re-exports both names and datasets and store re-export them
onward, so every existing caller keeps working unchanged.
These pins hold the identity chain, the module home, the
pickle paths, and the storage round trip.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import dataset_crud
import dataset_last_csv
import datasets
import dbconn
import engine
import run_save
import store

ROOT = Path(__file__).resolve().parent.parent

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
    ],
}


def _seeded_db(tmp_path):
    db = str(tmp_path / "sv.db")
    store.init_db(db)
    user_id = store.create_user(db, "sv_user", "sv-hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    return db, dataset_id


def test_reexport_identity():
    assert dataset_crud.set_last_csv is dataset_last_csv.set_last_csv
    assert dataset_crud.get_last_csv is dataset_last_csv.get_last_csv
    assert datasets.set_last_csv is dataset_last_csv.set_last_csv
    assert datasets.get_last_csv is dataset_last_csv.get_last_csv
    assert store.set_last_csv is dataset_last_csv.set_last_csv
    assert store.get_last_csv is dataset_last_csv.get_last_csv


def test_module_home():
    assert dataset_last_csv.set_last_csv.__module__ == "dataset_last_csv"
    assert dataset_last_csv.get_last_csv.__module__ == "dataset_last_csv"


def test_collaborator_identity():
    assert dataset_last_csv._connect is dataset_crud._connect
    assert dataset_last_csv._connect is dbconn.connect
    assert dataset_last_csv.engine is engine


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import dataset_last_csv;"
        " assert 'dataset_crud' not in sys.modules;"
        " assert 'datasets' not in sys.modules;"
        " assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), check=True)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(dataset_last_csv.set_last_csv, protocol=2)
    assert pickle.loads(blob) is dataset_last_csv.set_last_csv
    blob = pickle.dumps(dataset_last_csv.get_last_csv, protocol=2)
    assert pickle.loads(blob) is dataset_last_csv.get_last_csv


def test_pickle_old_path_resolves_through_reexport():
    original = dataset_last_csv.set_last_csv
    try:
        original.__module__ = "dataset_crud"
        blob = pickle.dumps(original, protocol=2)
    finally:
        original.__module__ = "dataset_last_csv"
    assert pickle.loads(blob) is original


def test_round_trip(tmp_path):
    db, dataset_id = _seeded_db(tmp_path)
    assert dataset_last_csv.get_last_csv(db, dataset_id) is None
    dataset_last_csv.set_last_csv(db, dataset_id, "order_id\n1\n",
                                  "orders.csv")
    assert dataset_last_csv.get_last_csv(db, dataset_id) == {
        "text": "order_id\n1\n",
        "filename": "orders.csv",
    }


def test_round_trip_across_facades(tmp_path):
    db, dataset_id = _seeded_db(tmp_path)
    store.set_last_csv(db, dataset_id, "a,a\n1,2\n", "via_store.csv")
    assert dataset_crud.get_last_csv(db, dataset_id) == {
        "text": "a,a\n1,2\n",
        "filename": "via_store.csv",
    }
    dataset_last_csv.set_last_csv(db, dataset_id, "b,b\n3,4\n",
                                  "via_leaf.csv")
    assert store.get_last_csv(db, dataset_id) == {
        "text": "b,b\n3,4\n",
        "filename": "via_leaf.csv",
    }


def test_get_unknown_dataset_returns_none(tmp_path):
    db, _dataset_id = _seeded_db(tmp_path)
    assert dataset_last_csv.get_last_csv(db, 999999) is None


def test_set_overwrites_previous(tmp_path):
    db, dataset_id = _seeded_db(tmp_path)
    dataset_last_csv.set_last_csv(db, dataset_id, "old\n", "old.csv")
    dataset_last_csv.set_last_csv(db, dataset_id, "new\n", "new.csv")
    assert dataset_last_csv.get_last_csv(db, dataset_id) == {
        "text": "new\n",
        "filename": "new.csv",
    }


def test_filename_shortened_to_cap(tmp_path):
    db, dataset_id = _seeded_db(tmp_path)
    long_name = "x" * (engine.MAX_FILENAME + 50) + ".csv"
    dataset_last_csv.set_last_csv(db, dataset_id, "a\n", long_name)
    stored = dataset_last_csv.get_last_csv(db, dataset_id)
    assert stored["filename"] == engine.shorten(long_name,
                                                engine.MAX_FILENAME)
    assert len(stored["filename"]) <= engine.MAX_FILENAME


def test_patch_directions(monkeypatch):
    def fake(*args, **kwargs):
        return None

    monkeypatch.setattr(dataset_crud, "set_last_csv", fake)
    assert dataset_crud.set_last_csv is fake
    assert dataset_last_csv.set_last_csv is not fake
    assert store.set_last_csv is not fake
    monkeypatch.undo()
    monkeypatch.setattr(dataset_last_csv, "set_last_csv", fake)
    assert dataset_last_csv.set_last_csv is fake
    assert dataset_crud.set_last_csv is not fake


def test_save_run_wrapper_seam_untouched():
    # dataset_crud.save_run stays the resident wrapper, not the
    # run_save leaf function; the SV move did not touch it.
    assert dataset_crud.save_run.__module__ == "dataset_crud"
    assert dataset_crud.save_run is not run_save.save_run
