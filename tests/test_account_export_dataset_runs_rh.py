"""Track RH pins: the per-dataset runs list lives in
account_export_dataset_runs and is re-exported by identity
through account_export_dataset; caps are read through
export_caps at call time.
"""

import pickle
import sqlite3
import subprocess
import sys

import account_export_dataset
import account_export_dataset_runs
import export_caps
from account_export_dataset_runs import _export_runs


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE contract_versions (
            id INTEGER PRIMARY KEY, version_no INTEGER);
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY, dataset_id INTEGER,
            filename TEXT, score REAL, errors INTEGER,
            warnings INTEGER, acknowledged_warnings INTEGER,
            total_rows INTEGER, checks_run INTEGER, source TEXT,
            created_at TEXT, duplicate_of_run_id INTEGER,
            violation_metadata_json TEXT,
            contract_version_id INTEGER);
        CREATE TABLE violations (run_id INTEGER);
        """
    )
    conn.execute(
        "INSERT INTO contract_versions (id, version_no)"
        " VALUES (7, 3)")
    conn.execute(
        "INSERT INTO runs (id, dataset_id, filename, score,"
        " errors, warnings, acknowledged_warnings, total_rows,"
        " checks_run, source, created_at, duplicate_of_run_id,"
        " violation_metadata_json, contract_version_id)"
        " VALUES (1, 42, 'a.csv', 100.0, 0, 0, 0, 10, 5,"
        " 'upload', '2026-01-01T00:00:00', NULL, '{}', 7)")
    conn.execute(
        "INSERT INTO runs (id, dataset_id, filename, score,"
        " errors, warnings, acknowledged_warnings, total_rows,"
        " checks_run, source, created_at, duplicate_of_run_id,"
        " violation_metadata_json, contract_version_id)"
        " VALUES (2, 42, 'b.csv', 90.0, 2, 0, 0, 10, 5,"
        " 'upload', '2026-01-02T00:00:00', NULL,"
        " '{\"violations_total\": 5,"
        " \"violations_truncated\": true}', 7)")
    conn.executemany(
        "INSERT INTO violations (run_id) VALUES (?)",
        [(2,), (2,)])
    conn.commit()
    return conn


def _ranged(_col):
    return "", ()


def _offset_of(_name):
    return 0


def test_reexport_identity():
    assert (
        account_export_dataset._export_runs
        is account_export_dataset_runs._export_runs
    )
    assert account_export_dataset._export_runs is _export_runs


def test_module_home():
    assert _export_runs.__module__ == "account_export_dataset_runs"


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import account_export_dataset_runs\n"
        "for name in ('account_export_dataset',"
        " 'account_export_sections', 'account_export',"
        " 'store'):\n"
        "    assert name not in sys.modules, name\n"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(_export_runs)
    assert pickle.loads(blob) is _export_runs


def test_round_trip_rows_and_budget():
    conn = _conn()
    runs, total, budget = _export_runs(
        conn, 42, _ranged, _offset_of, 10)
    assert total == 2
    assert budget == 8
    # Newest first in SQL, reversed to oldest first.
    assert [r["id"] for r in runs] == [1, 2]
    first, second = runs
    assert first["contract_version_no"] == 3
    assert first["violations_included"] == 0
    assert first["violations_total"] == 0
    assert first["violations_truncated"] is False
    assert "violation_metadata_json" not in first
    assert second["violations_included"] == 2
    assert second["violations_total"] == 5
    assert second["violations_truncated"] is True


def test_cap_read_through_export_caps_at_call_time(monkeypatch):
    conn = _conn()
    monkeypatch.setattr(
        export_caps, "EXPORT_MAX_RUNS_PER_DATASET", 1)
    runs, total, budget = _export_runs(
        conn, 42, _ranged, _offset_of, 10)
    assert total == 2
    assert len(runs) == 1
    assert budget == 9


def test_budget_governs_below_cap():
    conn = _conn()
    runs, total, budget = _export_runs(
        conn, 42, _ranged, _offset_of, 1)
    assert total == 2
    assert len(runs) == 1
    assert budget == 0


def test_empty_dataset():
    conn = _conn()
    runs, total, budget = _export_runs(
        conn, 99, _ranged, _offset_of, 10)
    assert runs == []
    assert total == 0
    assert budget == 10
