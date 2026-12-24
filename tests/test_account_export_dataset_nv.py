"""Track NV pins: _export_dataset moved verbatim from
account_export_sections.py into the account_export_dataset leaf.
account_export_sections and account_export re-export it, so
existing callers are unchanged; patch the section in the leaf.
"""

import pickle
import subprocess
import sys

import account_export
import account_export_dataset
import account_export_sections
import dataset_crud
import dataset_tags
import store_init
import users_settings

CONTRACT = {
    "columns": [
        {"name": "id", "type": "integer", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ]
}

RESULT = {
    "score": 90.0,
    "summary": {"errors": 1, "warnings": 2, "total_rows": 10,
                "checks_run": 4},
    "violations": [
        {"row": 2, "column": "amount", "rule": "type",
         "message": "not a number", "value": "abc",
         "severity": "error"},
    ],
    "total_rows": 10,
    "checks_run": 4,
    "column_stats": {},
}


def test_moved_name_identity():
    leaf = account_export_dataset._export_dataset
    assert account_export_sections._export_dataset is leaf
    assert account_export._export_dataset is leaf
    assert leaf.__module__ == "account_export_dataset"


def test_leaf_isolation():
    out = subprocess.run(
        [sys.executable, "-c",
         "import account_export_dataset, sys; "
         "bad = [m for m in ('account_export_sections', "
         "'account_export', 'store') if m in sys.modules]; "
         "print(bad)"],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "[]"


def test_pickle_by_leaf_and_old_paths():
    leaf = account_export_dataset._export_dataset
    assert pickle.loads(pickle.dumps(leaf)) is leaf
    old = b"caccount_export_sections\n_export_dataset\n."
    assert pickle.loads(old) is leaf


def _seed(db):
    store_init.init_db(db)
    uid = users_settings.create_user(db, "nv_user", "x" * 60)
    d1 = dataset_crud.create_dataset(db, uid, "Alpha", CONTRACT)
    d2 = dataset_crud.create_dataset(db, uid, "Beta", CONTRACT)
    dataset_tags.add_dataset_tags(db, d1, uid, ["weekly"])
    dataset_crud.save_run(db, d1, "alpha-1.csv", RESULT)
    return uid, d1, d2


def test_export_round_trip(tmp_path):
    db = str(tmp_path / "nv.db")
    uid, d1, d2 = _seed(db)
    data = account_export.export_account(db, uid)
    assert data is not None
    by_id = {entry["id"]: entry for entry in data["datasets"]}
    assert set(by_id) == {d1, d2}
    alpha = by_id[d1]
    assert alpha["name"] == "Alpha"
    assert alpha["contract"]["columns"][0]["name"] == "id"
    assert alpha["tags"] == ["weekly"]
    assert alpha["runs_included"] == 1
    assert alpha["runs_total"] == 1
    assert alpha["runs"][0]["filename"] == "alpha-1.csv"
    assert alpha["runs"][0]["violations_total"] == 1
    assert alpha["contract_versions_included"] == 1
    assert by_id[d2]["runs_included"] == 0


def test_caps_read_through_export_caps_at_call_time(
        tmp_path, monkeypatch):
    # The leaf reads caps through the export_caps module object,
    # so patching a cap on export_caps governs the section.
    import export_caps
    db = str(tmp_path / "nv.db")
    uid, d1, d2 = _seed(db)
    monkeypatch.setattr(
        export_caps, "EXPORT_MAX_RUNS_PER_DATASET", 0)
    data = account_export.export_account(db, uid)
    alpha = {e["id"]: e for e in data["datasets"]}[d1]
    assert alpha["runs_included"] == 0
    assert alpha["runs_total"] == 1
    assert alpha["runs_truncated"] is True


def test_export_dataset_id_quirk_preserved(tmp_path):
    # Preserved quirk (not fixed here): an unscoped export names
    # the last included dataset id, because the caller loop
    # reuses the dataset_id variable.
    db = str(tmp_path / "nv.db")
    uid, d1, d2 = _seed(db)
    data = account_export.export_account(db, uid)
    assert data["export_dataset_id"] == d2
    scoped = account_export.export_account(db, uid, dataset_id=d1)
    assert scoped["export_dataset_id"] == d1
