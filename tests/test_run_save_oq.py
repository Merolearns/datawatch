"""Track OQ pins: save_run body lives in run_save.py.

dataset_crud.save_run is a thin wrapper that passes its current
_check_run_quota and _utc_now globals into the leaf at call time,
so the datasets wiring and the dataset_crud patch seams keep
governing every save exactly as before the split.
"""

import inspect
import os
import pickle
import subprocess
import sys

import dataset_crud
import datasets
import dbconn
import run_save
import store
import timeutil

CONTRACT = {"columns": [{"name": "amount", "type": "number"}]}

RESULT = {
    "score": 90.0,
    "total_rows": 3,
    "checks_run": 4,
    "summary": {"errors": 1, "warnings": 0},
    "column_stats": {},
    "violations": [
        {
            "row": 2,
            "column": "amount",
            "rule": "type",
            "severity": "error",
            "message": "not a number",
            "value": "x",
        }
    ],
}


def _seed(tmp_path):
    db = str(tmp_path / "oq.db")
    store.init_db(db)
    uid = store.create_user(db, "oq_user", "hash")
    did = dataset_crud.create_dataset(db, uid, "Alpha", CONTRACT)
    return db, uid, did


def test_wrapper_identity_chain():
    assert datasets.save_run is dataset_crud.save_run
    assert store.save_run is dataset_crud.save_run


def test_wrapper_signature_matches_original():
    params = list(inspect.signature(dataset_crud.save_run).parameters)
    assert params == [
        "db_path",
        "dataset_id",
        "filename",
        "result",
        "profile",
        "source",
        "contract_version_id",
        "source_csv_text",
        "on_save",
        "content_hash",
        "duplicate_of_run_id",
    ]


def test_leaf_bindings_are_identical_objects():
    assert run_save._connect is dbconn.connect
    assert run_save._connect is dataset_crud._connect
    assert run_save._utc_now is timeutil.utc_now_iso
    assert run_save._utc_now is dataset_crud._utc_now


def test_leaf_isolation():
    code = (
        "import sys; import run_save; "
        "assert 'dataset_crud' not in sys.modules; "
        "assert 'datasets' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    subprocess.run([sys.executable, "-c", code], check=True, env=env)


def test_save_run_round_trip(tmp_path):
    db, uid, did = _seed(tmp_path)
    run_id = dataset_crud.save_run(db, did, "a.csv", RESULT)
    run = dataset_crud.get_run(db, run_id)
    assert run["score"] == 90.0
    assert run["errors"] == 1
    assert run["filename"] == "a.csv"
    with dbconn.connect(db) as conn:
        rows = conn.execute(
            "SELECT rule, severity FROM violations WHERE run_id = ?",
            (run_id,),
        ).fetchall()
    assert [tuple(r) for r in rows] == [("type", "error")]


def test_quota_seam_follows_dataset_crud(monkeypatch, tmp_path):
    db, uid, did = _seed(tmp_path)

    def blocked(conn, user_id):
        raise RuntimeError("quota blocked for oq pin")

    monkeypatch.setattr(dataset_crud, "_check_run_quota", blocked)
    try:
        dataset_crud.save_run(db, did, "a.csv", RESULT)
    except RuntimeError as exc:
        assert "quota blocked for oq pin" in str(exc)
    else:
        raise AssertionError("patched quota helper did not govern save_run")


def test_utc_now_seam_follows_dataset_crud(monkeypatch, tmp_path):
    db, uid, did = _seed(tmp_path)
    monkeypatch.setattr(
        dataset_crud, "_utc_now", lambda: "2028-01-01T12:00:00+00:00"
    )
    run_id = dataset_crud.save_run(db, did, "a.csv", RESULT)
    with dbconn.connect(db) as conn:
        created = conn.execute(
            "SELECT created_at FROM runs WHERE id = ?", (run_id,)
        ).fetchone()[0]
    assert created == "2028-01-01T12:00:00+00:00"


def test_leaf_patch_target_intercepts_wrapper(monkeypatch, tmp_path):
    db, uid, did = _seed(tmp_path)
    calls = []
    real = run_save.save_run

    def spy(*args, **kwargs):
        calls.append(kwargs.get("check_run_quota"))
        return real(*args, **kwargs)

    monkeypatch.setattr(run_save, "save_run", spy)
    dataset_crud.save_run(db, did, "a.csv", RESULT)
    assert calls == [dataset_crud._check_run_quota]


def test_pickle_paths():
    assert pickle.loads(pickle.dumps(dataset_crud.save_run)) is (
        dataset_crud.save_run
    )
    assert pickle.loads(pickle.dumps(run_save.save_run)) is run_save.save_run


def test_connect_seam_follows_dataset_crud(monkeypatch, tmp_path):
    db, uid, did = _seed(tmp_path)
    seen = []
    real_connect = dbconn.connect

    def spy_factory(path):
        seen.append(path)
        return real_connect(path)

    monkeypatch.setattr(dataset_crud, "_connect", spy_factory)
    dataset_crud.save_run(db, did, "a.csv", RESULT)
    assert seen == [db]


def test_leaf_direct_call_fails_closed_without_quota(tmp_path):
    db, uid, did = _seed(tmp_path)
    try:
        run_save.save_run(db, did, "a.csv", RESULT)
    except RuntimeError:
        pass
    else:
        raise AssertionError("leaf saved a run with no quota checker wired")
    with dbconn.connect(db) as conn:
        count = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    assert count == 0


def test_leaf_not_exposed_as_public_save_run():
    assert datasets.save_run is not run_save.save_run
    assert store.save_run is not run_save.save_run
