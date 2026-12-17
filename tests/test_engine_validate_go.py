"""Track GO pins: row validation gate and run diff from engine."""

import subprocess
import sys

import pytest

import engine
import row_validation

MOVED = [
    "ValidationBusy", "_validation_slots", "run_diff",
    "validate_rows", "validation_job",
]


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(engine, name) is getattr(row_validation, name)


def test_leaf_imports_without_engine():
    code = (
        "import sys; import row_validation; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_validate_rows_and_gate_round_trip():
    contract = {"columns": [{"name": "a"}]}
    engine.validate_rows([{"a": "1"}], contract)
    with pytest.raises(ValueError):
        engine.validate_rows([{"a": 1}], contract)

    @engine.validation_job
    def job():
        return "done"

    assert job() == "done"
    assert engine._validation_slots.acquire(blocking=False)
    assert engine._validation_slots.acquire(blocking=False)
    try:
        with pytest.raises(engine.ValidationBusy):
            job()
    finally:
        engine._validation_slots.release()
        engine._validation_slots.release()


def test_run_diff_round_trip():
    current = {
        "id": 2, "created_at": "2026-12-17", "score": 90.0,
        "total_rows": 10, "violations_total": 1,
        "violations_summary": [
            {"column": "a", "rule": "required",
             "severity": "error", "count": 1},
        ],
    }
    previous = {
        "id": 1, "created_at": "2026-12-16", "score": 100.0,
        "total_rows": 9, "violations_total": 0,
        "violations_summary": [],
    }
    diff = engine.run_diff(current, previous)
    assert diff["previous_run_id"] == 1
    assert diff["score_delta"] == -10.0
    assert diff["total_rows_delta"] == 1
    assert diff["new_violation_types"][0]["column"] == "a"
    assert engine.run_diff(current, None) is None
