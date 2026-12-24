"""Track ON pins: recent_deliveries and digest_rows live in
dataset_digest.py and are re-exported by datasets (and through it
store) as the identical objects."""

import pickle
import subprocess
import sys

import dataset_digest
import datasets
import dbconn
import store


def test_reexport_identity():
    assert datasets.recent_deliveries is dataset_digest.recent_deliveries
    assert datasets.digest_rows is dataset_digest.digest_rows
    assert store.recent_deliveries is dataset_digest.recent_deliveries
    assert store.digest_rows is dataset_digest.digest_rows


def test_connect_identity():
    assert dataset_digest._connect is dbconn.connect
    assert dataset_digest._connect is datasets._connect


def test_leaf_isolation():
    code = (
        "import sys; import dataset_digest; "
        "assert 'datasets' not in sys.modules, 'datasets leaked'; "
        "assert 'store' not in sys.modules, 'store leaked'; "
        "assert 'dataset_crud' not in sys.modules, 'dataset_crud leaked'"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_leaf_and_old_paths():
    assert (
        pickle.loads(pickle.dumps(dataset_digest.digest_rows))
        is dataset_digest.digest_rows
    )
    assert (
        pickle.loads(pickle.dumps(dataset_digest.recent_deliveries))
        is dataset_digest.recent_deliveries
    )
    # Pickles written before the move name the datasets module;
    # they resolve through the re-export to the same objects.
    assert (
        pickle.loads(b"cdatasets\ndigest_rows\n.")
        is dataset_digest.digest_rows
    )
    assert (
        pickle.loads(b"cdatasets\nrecent_deliveries\n.")
        is dataset_digest.recent_deliveries
    )


def _seed(tmp_path):
    db_path = str(tmp_path / "digest.db")
    store.init_db(db_path)
    user_id = store.create_user(db_path, "digest_user", "hash")
    contract = {
        "columns": [
            {"name": "id", "type": "integer", "required": True},
            {"name": "amount", "type": "number", "required": True},
        ]
    }
    dataset_id = store.create_dataset(
        db_path, user_id, "Client file", contract
    )
    return db_path, user_id, dataset_id


def _result(score, total_rows=3):
    return {
        "score": score,
        "total_rows": total_rows,
        "checks_run": 2,
        "column_stats": {},
        "summary": {"errors": 0, "warnings": 0},
        "violations": [],
    }


def test_recent_deliveries_round_trip(tmp_path):
    db_path, _user_id, dataset_id = _seed(tmp_path)
    store.save_run(
        db_path, dataset_id, "a.csv", _result(100.0), source="manual"
    )
    store.save_run(
        db_path, dataset_id, "b.csv", _result(90.0), source="api"
    )
    # Scheduled re-checks never count as deliveries.
    store.save_run(
        db_path, dataset_id, "c.csv", _result(50.0), source="scheduled"
    )
    # A run with no rows is not a delivery either.
    store.save_run(
        db_path,
        dataset_id,
        "d.csv",
        _result(10.0, total_rows=0),
        source="manual",
    )
    rows = dataset_digest.recent_deliveries(db_path, dataset_id)
    assert [row["score"] for row in rows] == [90.0, 100.0]
    assert all(row["errors"] == 0 for row in rows)
    # The re-export through datasets returns the same rows.
    assert datasets.recent_deliveries(db_path, dataset_id) == rows


def test_digest_rows_round_trip(tmp_path):
    db_path, user_id, dataset_id = _seed(tmp_path)
    store.save_run(
        db_path, dataset_id, "a.csv", _result(100.0), source="manual"
    )
    store.save_run(
        db_path, dataset_id, "b.csv", _result(80.0), source="url"
    )
    store.save_run(
        db_path, dataset_id, "c.csv", _result(50.0), source="scheduled"
    )
    rows = dataset_digest.digest_rows(
        db_path, user_id, "2000-01-01T00:00:00+00:00"
    )
    assert len(rows) == 1
    entry = rows[0]
    assert entry["id"] == dataset_id
    assert entry["name"] == "Client file"
    assert entry["deliveries"] == 2
    assert entry["avg_score"] == 90.0
    assert entry["first_score"] == 100.0
    assert entry["last_score"] == 80.0
    assert entry["is_sample"] is False
    assert entry["acknowledgement_excess_reasons"] == {}
    assert entry["acknowledgement_guard_reasons"] == {}
    assert entry["acknowledgement_guard_derived_runs"] == 0
    # A window after every run sees no deliveries.
    later = dataset_digest.digest_rows(
        db_path, user_id, "2999-01-01T00:00:00+00:00"
    )
    assert later[0]["deliveries"] == 0
    # Another account sees no rows at all.
    other_id = store.create_user(db_path, "other_user", "hash")
    assert (
        dataset_digest.digest_rows(
            db_path, other_id, "2000-01-01T00:00:00+00:00"
        )
        == []
    )
