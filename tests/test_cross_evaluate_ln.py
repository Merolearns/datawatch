"""Track LN pins: cross-field rule evaluation in a leaf module.

The evaluation driver moved verbatim from cross_rules.py into
cross_evaluate.py. cross_rules re-exports it identically, so
engine keeps the same object and callers are unchanged.
cross_evaluate is canonical for patching this name.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import cross_evaluate
import cross_rules
import engine


def test_moved_name_reexported_identically():
    leaf = cross_evaluate._evaluate_cross_rules
    assert cross_rules._evaluate_cross_rules is leaf
    assert engine._evaluate_cross_rules is leaf


def test_leaf_does_not_import_cross_rules_or_engine():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import cross_evaluate; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_row_rules_round_trip():
    contract = {
        "columns": [
            {"name": "a", "type": "integer"},
            {"name": "b", "type": "integer"},
            {"name": "qty", "type": "number"},
            {"name": "price", "type": "number"},
            {"name": "total", "type": "number"},
            {"name": "start", "type": "date"},
            {"name": "end", "type": "date"},
            {"name": "status", "type": "string"},
            {"name": "note", "type": "string"},
        ],
        "cross_rules": [
            {"kind": "compare", "left": "a", "op": "lte",
             "right": "b"},
            {"kind": "product", "left": "qty", "right": "price",
             "result": "total"},
            {"kind": "date_order", "left": "start", "right": "end"},
            {"kind": "required_if", "when_column": "status",
             "when_value": "closed", "column": "note"},
        ],
    }
    resolved = {c["name"]: c["name"] for c in contract["columns"]}
    bad = {
        "a": "2", "b": "1", "qty": "0.1", "price": "0.2",
        "total": "0.020000000000000001", "start": "2026-02-01",
        "end": "2026-01-01", "status": "closed", "note": "",
    }
    violations = []
    checks, skipped, filtered = cross_evaluate._evaluate_cross_rules(
        [bad], contract, resolved, violations)
    assert (checks, skipped, filtered) == (4, 0, 0)
    kinds = sorted(v["rule"] for v in violations)
    assert kinds == [
        "compare", "date_order", "product", "required_if"]
    # Exact Decimal arithmetic: 0.1 x 0.2 is exactly 0.02, so the
    # near-miss total above fails and the exact total passes.
    good = dict(bad, a="1", total="0.02", end="2026-03-01",
                note="done")
    violations = []
    checks, skipped, filtered = cross_evaluate._evaluate_cross_rules(
        [good], contract, resolved, violations)
    assert (checks, skipped, filtered) == (4, 0, 0)
    assert violations == []


def test_aggregate_and_missing_group_round_trip():
    contract = {
        "columns": [{"name": "amount", "type": "number"}],
        "cross_rules": [
            {"kind": "sum_equals", "column": "amount",
             "expected": 10},
        ],
    }
    violations = []
    checks, skipped, filtered = cross_evaluate._evaluate_cross_rules(
        [{"amount": "4"}, {"amount": "6"}], contract,
        {"amount": "amount"}, violations)
    assert (checks, skipped, filtered) == (1, 0, 0)
    assert violations == []
    violations = []
    checks, skipped, filtered = cross_evaluate._evaluate_cross_rules(
        [{"amount": "4"}, {"amount": "5"}], contract,
        {"amount": "amount"}, violations)
    assert checks == 1
    assert len(violations) == 1
    assert violations[0]["row"] is None
    # A grouped rule whose group column never arrived still runs
    # one presence check per expected group and flags each absence.
    grouped = {
        "columns": [{"name": "amount", "type": "number"}],
        "cross_rules": [
            {"kind": "group_count_band", "group_by": "site",
             "min": 1, "max": 5,
             "expected_groups": ["North", "East"]},
        ],
    }
    violations = []
    checks, skipped, filtered = cross_evaluate._evaluate_cross_rules(
        [{"amount": "4"}], grouped, {"amount": "amount"},
        violations)
    assert checks == 2
    assert len(violations) == 2


def test_moved_name_pickle_by_leaf_path():
    func = cross_evaluate._evaluate_cross_rules
    assert pickle.loads(pickle.dumps(func)) is func
