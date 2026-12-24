"""Track QO pins: run summary aggregates live in run_summaries.

run_history re-exports every moved name identically, and store's
re-export chain resolves to the same objects, so existing callers
are unchanged. The leaf never imports run_history or store.
"""

import json
import pickle
import subprocess
import sys
from pathlib import Path

import dbconn
import run_history
import run_summaries
import store

MOVED = (
    "_run_summary",
    "_SUMMARY_COLUMNS",
    "_SUMMARY_FROM",
    "previous_run_summary",
    "run_summaries",
)

ROOT = Path(__file__).resolve().parent.parent


def test_moved_names_identical_through_run_history():
    for name in MOVED:
        assert getattr(run_history, name) is getattr(run_summaries, name), name


def test_moved_names_identical_through_store():
    for name in MOVED:
        assert getattr(store, name) is getattr(run_summaries, name), name


def test_leaf_connect_is_dbconn_factory():
    assert run_summaries._connect is dbconn.connect


def test_leaf_imports_without_run_history_or_store():
    code = (
        "import sys; import run_summaries; "
        "assert 'run_history' not in sys.modules, 'run_history loaded'; "
        "assert 'store' not in sys.modules, 'store loaded'; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    for name in ("run_summaries", "previous_run_summary", "_run_summary"):
        fn = getattr(run_summaries, name)
        assert pickle.loads(pickle.dumps(fn)) is fn, name


def test_old_path_pickle_resolves_through_reexport():
    loaded = pickle.loads(b"crun_history\nrun_summaries\n.")
    assert loaded is run_summaries.run_summaries
    loaded = pickle.loads(b"crun_history\n_SUMMARY_COLUMNS\n.")
    assert loaded is run_summaries._SUMMARY_COLUMNS


def _seed_db(tmp_path):
    db = str(tmp_path / "summaries.db")
    with dbconn.connect(db) as conn:
        conn.execute(
            "CREATE TABLE contract_versions (id INTEGER PRIMARY KEY,"
            " version_no INTEGER)"
        )
        conn.execute(
            "CREATE TABLE runs (id INTEGER PRIMARY KEY, dataset_id INTEGER,"
            " filename TEXT, score REAL, errors INTEGER, warnings INTEGER,"
            " acknowledged_warnings INTEGER,"
            " acknowledgement_excess_warnings INTEGER,"
            " acknowledgement_aggregate_excess_warnings INTEGER,"
            " acknowledgement_deviation_excess_warnings INTEGER,"
            " acknowledgement_aggregate_deviation_excess_warnings INTEGER,"
            " total_rows INTEGER, checks_run INTEGER, source TEXT,"
            " created_at TEXT, contract_version_id INTEGER,"
            " violation_metadata_json TEXT, duplicate_of_run_id INTEGER)"
        )
        conn.execute(
            "CREATE TABLE violations (run_id INTEGER, column_name TEXT,"
            " rule TEXT, severity TEXT, acknowledged INTEGER)"
        )
        conn.execute("INSERT INTO contract_versions VALUES (7, 3)")
        # Run 1: legacy, no metadata; aggregates come from violations.
        conn.execute(
            "INSERT INTO runs VALUES (1, 42, 'a.csv', 90.0, 2, 1, 1, 0, 0,"
            " 0, 0, 10, 5, 'manual', '2026-12-20T00:00:00', NULL, NULL, NULL)"
        )
        conn.executemany(
            "INSERT INTO violations VALUES (1, ?, ?, ?, ?)",
            [
                ("email", "required", "error", 0),
                ("email", "required", "error", 0),
                ("email", "format", "warning", 1),
            ],
        )
        # Run 2: metadata aggregates win; contract version joins in.
        metadata = json.dumps(
            {
                "violations_total": 5,
                "violations_summary": [
                    {"column": "email", "rule": "required",
                     "severity": "error", "count": 5}
                ],
                "acknowledgement_excess_detail": [],
            }
        )
        conn.execute(
            "INSERT INTO runs VALUES (2, 42, 'b.csv', 95.0, 5, 0, 0, 0, 0,"
            " 0, 0, 12, 6, 'api', '2026-12-21T00:00:00', 7, ?, NULL)",
            (metadata,),
        )
    return db


def test_run_summaries_round_trip(tmp_path):
    db = _seed_db(tmp_path)
    summaries = run_summaries.run_summaries(db, 42)
    assert [s["id"] for s in summaries] == [2, 1]
    newest, legacy = summaries
    assert newest["violations_total"] == 5
    assert newest["violations_summary"][0]["count"] == 5
    assert newest["acknowledgement_excess_reasons"] == {}
    assert newest["contract_version_no"] == 3
    assert legacy["violations_total"] == 3
    groups = {(g["column"], g["rule"]): g for g in legacy["violations_summary"]}
    assert groups[("email", "required")]["count"] == 2
    assert "acknowledged" not in groups[("email", "required")]
    assert groups[("email", "format")].get("acknowledged") is True
    assert legacy["contract_version_no"] is None


def test_previous_run_summary_round_trip(tmp_path):
    db = _seed_db(tmp_path)
    previous = run_history.previous_run_summary(db, 42, 2)
    assert previous["id"] == 1
    assert previous["violations_total"] == 3
    assert run_history.previous_run_summary(db, 42, 1) is None


def test_run_summaries_limit_and_empty(tmp_path):
    db = _seed_db(tmp_path)
    assert len(run_summaries.run_summaries(db, 42, limit=1)) == 1
    assert run_summaries.run_summaries(db, 999) == []
