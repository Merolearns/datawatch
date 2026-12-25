"""Track SH pins: suggestion lookup lives in group_rename_lookup.

accept_group_rename stays resident in group_rename_review (its
module home is pinned by earlier tracks); only the guard and
lookup phase moved. These pins hold the re-export identity, the
module homes, the exact refusal wording, the accept round trip,
and the patch asymmetry in both directions: the resident resolves
find_rename_suggestion through its own binding, and the leaf
resolves its collaborators through its own globals.
"""

import os
import pickle
import subprocess
import sys

os.environ.setdefault("DATAWATCH_NO_SCHEDULER", "1")

import acks
import dbconn
import engine
import group_rename_lookup
import group_rename_review
import group_rename_suggestions
import store
import timeutil

CONTRACT = {
    "columns": [
        {"name": "region", "type": "string", "required": True},
        {"name": "amount", "type": "number", "required": True},
    ],
    "cross_rules": [
        {
            "kind": "group_unique",
            "column": "amount",
            "group_by": "region",
            "expected_groups": ["North", "South"],
        },
    ],
}
CSV_TEXT = "region,amount\nNroth,10\nSouth,20\n"


def _seed(tmp_path, with_run=True):
    db = str(tmp_path / "datawatch.db")
    store.init_db(db)
    uid = store.create_user(db, "owner", "hash")
    did = store.create_dataset(db, uid, "Deliveries", CONTRACT)
    if with_run:
        with dbconn.connect(db) as conn:
            conn.execute(
                "INSERT INTO runs (dataset_id, filename, score,"
                " errors, warnings, total_rows, checks_run,"
                " column_stats_json, created_at, source_csv_text)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    did, "f.csv", 100.0, 0, 0, 2, 1, "{}",
                    timeutil.utc_now_iso(), CSV_TEXT,
                ),
            )
    return db, uid, did


def _lookup(db, did, uid, **overrides):
    args = {
        "expected": "North",
        "arrived": "Nroth",
        "list_name": None,
        "rule_index": 0,
    }
    args.update(overrides)
    with dbconn.connect(db) as conn:
        return group_rename_lookup.find_rename_suggestion(
            conn, did, uid, **args
        )


def test_reexport_identity():
    assert (
        group_rename_review.find_rename_suggestion
        is group_rename_lookup.find_rename_suggestion
    )


def test_module_homes():
    assert (
        group_rename_lookup.find_rename_suggestion.__module__
        == "group_rename_lookup"
    )
    assert (
        group_rename_review.accept_group_rename.__module__
        == "group_rename_review"
    )


def test_collaborator_identity():
    leaf = group_rename_lookup
    assert leaf._owned_dataset is acks._owned_dataset
    assert leaf._owned_dataset is group_rename_review._owned_dataset
    assert (
        leaf._latest_run_source
        is group_rename_suggestions._latest_run_source
    )
    assert (
        leaf._contract_headers
        is group_rename_suggestions._contract_headers
    )
    assert leaf.engine is engine


def test_leaf_import_isolated():
    root = os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    code = (
        "import sys\n"
        "import group_rename_lookup\n"
        "assert 'group_rename_review' not in sys.modules\n"
        "assert 'group_rename' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    env = dict(os.environ, PYTHONPATH=root)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(
        group_rename_lookup.find_rename_suggestion, protocol=2
    )
    assert (
        pickle.loads(blob)
        is group_rename_lookup.find_rename_suggestion
    )


def test_old_path_pickle_resolves_through_reexport():
    func = group_rename_lookup.find_rename_suggestion
    original = func.__module__
    try:
        func.__module__ = "group_rename_review"
        blob = pickle.dumps(func, protocol=2)
    finally:
        func.__module__ = original
    assert pickle.loads(blob) is func


def test_lookup_round_trip(tmp_path):
    db, uid, did = _seed(tmp_path)
    row, contract, match, error = _lookup(db, did, uid)
    assert error is None
    assert row["id"] == did
    assert contract == CONTRACT
    assert match["expected"] == "North"
    assert match["arrived"] == "Nroth"
    assert match["group_by"] == "region"
    assert match["list_name"] is None
    assert match["rule_index"] == 0


def test_lookup_refuses_wrong_owner(tmp_path):
    db, uid, did = _seed(tmp_path)
    row, contract, match, error = _lookup(db, did, uid + 999)
    assert (row, contract, match) == (None, None, None)
    assert error == "Dataset not found."


def test_lookup_refuses_stale_contract_version(tmp_path):
    db, uid, did = _seed(tmp_path)
    _row, _contract, _match, error = _lookup(
        db, did, uid, contract_version_id=999
    )
    assert error == (
        "The contract changed since this suggestion. "
        "Review the current suggestions."
    )


def test_lookup_refuses_stale_run(tmp_path):
    db, uid, did = _seed(tmp_path)
    _row, _contract, _match, error = _lookup(
        db, did, uid, run_id=999
    )
    assert error == (
        "A newer run has arrived since this suggestion. "
        "Review the latest run before accepting renames."
    )


def test_lookup_refuses_without_any_run(tmp_path):
    db, uid, did = _seed(tmp_path, with_run=False)
    _row, _contract, _match, error = _lookup(db, did, uid)
    assert error == (
        "A newer run has arrived since this suggestion. "
        "Review the latest run before accepting renames."
    )


def test_lookup_refuses_unmatched_suggestion(tmp_path):
    db, uid, did = _seed(tmp_path)
    _row, _contract, _match, error = _lookup(
        db, did, uid, expected="South", arrived="Sotuh"
    )
    assert error == (
        "That rename is no longer suggested by the latest "
        "run. Review the current suggestions."
    )


def test_accept_round_trip_through_lookup(tmp_path):
    db, uid, did = _seed(tmp_path)
    version, error = store.accept_group_rename(
        db, did, uid,
        list_name=None, rule_index=0,
        expected="North", arrived="Nroth",
    )
    assert error is None
    assert version == 2
    with dbconn.connect(db) as conn:
        row = conn.execute(
            "SELECT contract_json FROM datasets WHERE id = ?",
            (did,),
        ).fetchone()
    import json

    contract = json.loads(row["contract_json"])
    assert contract["cross_rules"][0]["expected_groups"] == [
        "Nroth", "South",
    ]


def test_patching_resident_name_governs_accept(
    tmp_path, monkeypatch
):
    db, uid, did = _seed(tmp_path)
    monkeypatch.setattr(
        group_rename_review,
        "find_rename_suggestion",
        lambda *a, **k: (None, None, None, "sentinel refusal"),
    )
    version, error = store.accept_group_rename(
        db, did, uid,
        list_name=None, rule_index=0,
        expected="North", arrived="Nroth",
    )
    assert (version, error) == (None, "sentinel refusal")


def test_patching_leaf_name_does_not_rebind_resident(
    tmp_path, monkeypatch
):
    db, uid, did = _seed(tmp_path)
    monkeypatch.setattr(
        group_rename_lookup,
        "find_rename_suggestion",
        lambda *a, **k: (None, None, None, "leaf sentinel"),
    )
    version, error = store.accept_group_rename(
        db, did, uid,
        list_name=None, rule_index=0,
        expected="North", arrived="Nroth",
    )
    assert error is None
    assert version == 2


def test_patching_leaf_collaborator_governs_lookup(
    tmp_path, monkeypatch
):
    db, uid, did = _seed(tmp_path)
    monkeypatch.setattr(
        group_rename_lookup,
        "_latest_run_source",
        lambda conn, dataset_id: (None, None, None),
    )
    _row, _contract, _match, error = _lookup(db, did, uid)
    assert error == (
        "A newer run has arrived since this suggestion. "
        "Review the latest run before accepting renames."
    )


def test_patching_resident_collaborator_does_not_reach_leaf(
    tmp_path, monkeypatch
):
    db, uid, did = _seed(tmp_path)

    def boom(conn, dataset_id):
        raise AssertionError("resident binding must not be used")

    monkeypatch.setattr(
        group_rename_review, "_latest_run_source", boom
    )
    row, contract, match, error = _lookup(db, did, uid)
    assert error is None
    assert match["expected"] == "North"
