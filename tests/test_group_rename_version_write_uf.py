"""Track UF pins: contract version writing lives in
group_rename_version_write; group_rename_review re-exports the
name identically and accept_group_rename stays resident in
group_rename_review with unchanged behavior.
"""

import pickle
import sqlite3
import subprocess
import sys

import group_rename
import group_rename_review
import group_rename_version_write as leaf
import timeutil


def test_review_reexport_is_leaf_function():
    assert group_rename_review.write_contract_version is (
        leaf.write_contract_version
    )


def test_module_homes():
    assert leaf.write_contract_version.__module__ == (
        "group_rename_version_write"
    )
    assert group_rename_review.accept_group_rename.__module__ == (
        "group_rename_review"
    )


def test_accept_identity_chain_unchanged():
    assert group_rename.accept_group_rename is (
        group_rename_review.accept_group_rename
    )


def test_shared_clock_identity():
    assert leaf._utc_now is group_rename_review._utc_now
    assert leaf._utc_now is timeutil.utc_now_iso


def test_leaf_imports_without_review_or_store():
    code = (
        "import sys\n"
        "import group_rename_version_write\n"
        "assert 'group_rename_review' not in sys.modules\n"
        "assert 'group_rename' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_round_trip_protocol_2():
    blob = pickle.dumps(leaf.write_contract_version, protocol=2)
    assert pickle.loads(blob) is leaf.write_contract_version
    blob = pickle.dumps(
        group_rename_review.write_contract_version, protocol=2
    )
    assert pickle.loads(blob) is leaf.write_contract_version


_SCHEMA = """
CREATE TABLE contract_versions (
    id INTEGER PRIMARY KEY,
    dataset_id INTEGER NOT NULL,
    version_no INTEGER NOT NULL,
    contract_json TEXT NOT NULL,
    created_by_user_id INTEGER,
    change_summary TEXT,
    created_at TEXT
);
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY,
    contract_json TEXT,
    current_contract_version_id INTEGER
);
"""


def _conn(tmp_path):
    conn = sqlite3.connect(tmp_path / "versions.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT INTO datasets (id, contract_json,"
        " current_contract_version_id) VALUES (7, '{}', NULL)"
    )
    conn.commit()
    return conn


def test_first_write_numbers_from_zero(tmp_path):
    conn = _conn(tmp_path)
    contract = {"columns": [], "expected_lists": {"g": ["a"]}}
    prev_no, new_no, version_id = leaf.write_contract_version(
        conn, 7, 3, contract, transition=False
    )
    assert (prev_no, new_no) == (0, 1)
    row = conn.execute(
        "SELECT * FROM contract_versions WHERE id = ?",
        (version_id,),
    ).fetchone()
    assert row["dataset_id"] == 7
    assert row["version_no"] == 1
    assert row["created_by_user_id"] == 3
    assert row["change_summary"] == "Expected group rename accepted"
    assert row["created_at"]
    import json

    assert json.loads(row["contract_json"]) == contract
    dataset = conn.execute(
        "SELECT contract_json, current_contract_version_id"
        " FROM datasets WHERE id = 7"
    ).fetchone()
    assert dataset["current_contract_version_id"] == version_id
    assert json.loads(dataset["contract_json"]) == contract


def test_second_write_increments_and_transition_summary(tmp_path):
    conn = _conn(tmp_path)
    leaf.write_contract_version(
        conn, 7, 3, {"v": 1}, transition=False
    )
    prev_no, new_no, version_id = (
        group_rename_review.write_contract_version(
            conn, 7, 3, {"v": 2}, transition=True
        )
    )
    assert (prev_no, new_no) == (1, 2)
    row = conn.execute(
        "SELECT change_summary FROM contract_versions WHERE id = ?",
        (version_id,),
    ).fetchone()
    assert row["change_summary"] == (
        "Expected group rename transition started"
    )
    dataset = conn.execute(
        "SELECT current_contract_version_id FROM datasets"
        " WHERE id = 7"
    ).fetchone()
    assert dataset["current_contract_version_id"] == version_id


def test_numbering_is_per_dataset(tmp_path):
    conn = _conn(tmp_path)
    conn.execute(
        "INSERT INTO datasets (id, contract_json,"
        " current_contract_version_id) VALUES (8, '{}', NULL)"
    )
    leaf.write_contract_version(
        conn, 7, 3, {"v": 1}, transition=False
    )
    prev_no, new_no, _vid = leaf.write_contract_version(
        conn, 8, 3, {"v": 1}, transition=False
    )
    assert (prev_no, new_no) == (0, 1)
