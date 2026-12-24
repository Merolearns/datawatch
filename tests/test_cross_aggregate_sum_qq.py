"""Track QQ pins: the sum_equals branch lives in
cross_aggregate_sum, re-exported identically by cross_aggregate,
with exact Decimal behavior unchanged.
"""

import pickle
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import cross_aggregate
import cross_aggregate_sum

ROOT = Path(__file__).resolve().parent.parent

COLUMNS = {"amount": {"type": "number"}, "total": {"type": "number"}}
HEADERS = {"amount": "Amt", "total": "Tot"}


def _run(rule, rows, severity="error"):
    violations = []
    result = cross_aggregate._evaluate_aggregate_rule(
        rule, rows, COLUMNS, HEADERS, violations, severity
    )
    return result, violations


def test_reexport_identity():
    assert (
        cross_aggregate._evaluate_sum_equals
        is cross_aggregate_sum._evaluate_sum_equals
    )


def test_leaf_isolation():
    code = (
        "import cross_aggregate_sum, sys\n"
        "assert 'cross_aggregate' not in sys.modules\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(cross_aggregate_sum._evaluate_sum_equals)
    assert b"cross_aggregate_sum" in blob
    assert pickle.loads(blob) is cross_aggregate_sum._evaluate_sum_equals


def test_old_path_pickle_resolves_through_reexport():
    fn = pickle.loads(b"ccross_aggregate\n_evaluate_sum_equals\n.")
    assert fn is cross_aggregate_sum._evaluate_sum_equals


def test_constant_total_passes():
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "30"},
        [{"Amt": "10"}, {"Amt": "20"}],
    )
    assert result == (1, 0, 0)
    assert violations == []


def test_constant_total_failure_exact_deviation():
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "25"},
        [{"Amt": "10"}, {"Amt": "20"}],
    )
    assert result == (1, 0, 0)
    assert len(violations) == 1
    violation = violations[0]
    assert violation["rule"] == "sum_equals"
    assert violation["column"] == "amount"
    assert violation["value"] == "30"
    assert violation["deviation"] == "5"
    assert violation["expected"] == "25"
    assert violation["message"].startswith("amount sums to 30")


def test_decimal_exactness_no_float_error():
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "0.3"},
        [{"Amt": "0.1"}, {"Amt": "0.2"}],
    )
    assert result == (1, 0, 0)
    assert violations == []


def test_blank_cells_counted_as_excluded():
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "10"},
        [{"Amt": "10"}, {"Amt": ""}],
    )
    assert result == (1, 1, 0)
    assert violations == []


def test_header_total_passes():
    result, violations = _run(
        {
            "kind": "sum_equals", "column": "amount",
            "expected_column": "total",
        },
        [{"Amt": "10", "Tot": "30"}, {"Amt": "20", "Tot": "30"}],
    )
    assert result == (1, 0, 0)
    assert violations == []


def test_header_total_disagreement_fails():
    result, violations = _run(
        {
            "kind": "sum_equals", "column": "amount",
            "expected_column": "total",
        },
        [{"Amt": "10", "Tot": "30"}, {"Amt": "20", "Tot": "31"}],
    )
    assert result == (1, 0, 0)
    assert len(violations) == 1
    assert "must hold one total for the whole file" in (
        violations[0]["message"]
    )
    assert "deviation" not in violations[0]


def test_header_total_blank_everywhere_fails():
    result, violations = _run(
        {
            "kind": "sum_equals", "column": "amount",
            "expected_column": "total",
        },
        [{"Amt": "10", "Tot": ""}, {"Amt": "20", "Tot": ""}],
    )
    assert result == (1, 0, 0)
    assert len(violations) == 1
    assert "blank or invalid on every row" in violations[0]["message"]


def test_tolerance_window():
    rule = {
        "kind": "sum_equals", "column": "amount",
        "expected": "30", "tolerance": "5",
    }
    result, violations = _run(rule, [{"Amt": "34"}])
    assert violations == []
    result, violations = _run(rule, [{"Amt": "36"}])
    assert len(violations) == 1
    assert "(tolerance 5)" in violations[0]["message"]


def test_warning_severity_passes_through():
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "25"},
        [{"Amt": "30"}],
        severity="warning",
    )
    assert len(violations) == 1
    assert violations[0]["severity"] == "warning"


def test_leaf_direct_round_trip():
    violations = []
    result = cross_aggregate_sum._evaluate_sum_equals(
        {"kind": "sum_equals", "column": "amount", "expected": "30"},
        [{"Amt": "10"}, {"Amt": "20"}],
        COLUMNS, ["Amt"], "amount", Decimal("30"), 0, 0, 0,
        Decimal("0"), "error", violations,
    )
    assert result == (1, 0, 0)
    assert violations == []


def test_patch_on_cross_aggregate_intercepts(monkeypatch):
    def sentinel(*args):
        return (99, 98, 97)

    monkeypatch.setattr(
        cross_aggregate, "_evaluate_sum_equals", sentinel
    )
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "30"},
        [{"Amt": "30"}],
    )
    assert result == (99, 98, 97)


def test_patch_on_leaf_does_not_intercept(monkeypatch):
    def sentinel(*args):
        return (99, 98, 97)

    monkeypatch.setattr(
        cross_aggregate_sum, "_evaluate_sum_equals", sentinel
    )
    result, violations = _run(
        {"kind": "sum_equals", "column": "amount", "expected": "30"},
        [{"Amt": "30"}],
    )
    assert result == (1, 0, 0)
    assert violations == []
