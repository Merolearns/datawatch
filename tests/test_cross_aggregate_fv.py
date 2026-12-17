"""Track FV: aggregate evaluation in cross_aggregate."""

import subprocess
import sys
from decimal import Decimal

import cross_aggregate
import cross_rules
import engine

MOVED = [
    "_column_total", "_edit_distance", "_evaluate_aggregate_rule",
    "_evaluate_group_rule", "_excluded_note",
    "_expected_group_failures", "_filter_note", "_filtered_rows",
    "_group_rows", "_normalize_group_name", "_report_group_failures",
    "_zero_filter_failure", "group_names_look_alike",
    "pair_group_renames",
]


def test_moved_names_identical():
    assert len(MOVED) == 14
    for name in MOVED:
        assert getattr(cross_rules, name) is getattr(
            cross_aggregate, name), name
        assert getattr(engine, name) is getattr(
            cross_aggregate, name), name


def test_leaf_imports_without_cross_rules():
    code = (
        "import sys; import cross_aggregate; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_aggregate_round_trip():
    columns = {"amount": {"name": "amount", "type": "number"}}
    headers = {"amount": "amount"}
    rows = [{"amount": "10"}, {"amount": "2.5"}, {"amount": ""}]
    total, excluded = cross_aggregate._column_total(
        rows, "amount", "number")
    assert total == Decimal("12.5")
    assert excluded == 1
    violations = []
    rule = {"kind": "sum_equals", "column": "amount",
            "expected": 20}
    checks, skipped, filtered = (
        cross_rules._evaluate_aggregate_rule(
            rule, rows, columns, headers, violations))
    assert (checks, skipped, filtered) == (1, 1, 0)
    assert len(violations) == 1
    assert violations[0]["rule"] == "sum_equals"
    assert violations[0]["row"] is None
    # A matching total stays quiet through the engine name too.
    quiet = []
    engine._evaluate_aggregate_rule(
        {"kind": "sum_equals", "column": "amount",
         "expected": 12.5},
        rows, columns, headers, quiet)
    assert quiet == []


def test_group_and_rename_round_trip():
    assert cross_aggregate.group_names_look_alike("North", "Nroth")
    assert not cross_aggregate.group_names_look_alike(
        "Warehouse 9", "Warehouse 8")
    pairs = cross_rules.pair_group_renames(
        ["North", "South"], ["Nroth", "East"])
    assert pairs == {"North": "Nroth"}
    columns = {
        "site": {"name": "site", "type": "string"},
        "amount": {"name": "amount", "type": "number"},
    }
    headers = {"site": "site", "amount": "amount"}
    rows = [
        {"site": "North", "amount": "5"},
        {"site": "North", "amount": "5"},
        {"site": "South", "amount": "3"},
    ]
    violations = []
    rule = {"kind": "group_sum_equals", "group_by": "site",
            "column": "amount", "expected": 10}
    checks, skipped, filtered = (
        cross_aggregate._evaluate_group_rule(
            rule, rows, columns, headers, violations, "error"))
    assert checks == 2
    assert skipped == 0
    assert filtered == 0
    assert len(violations) == 1
    assert "South" in violations[0]["message"]
