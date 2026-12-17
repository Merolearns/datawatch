"""Track HJ pins: grouped rule evaluation lives in cross_group."""

import subprocess
import sys
from decimal import Decimal

import cross_aggregate
import cross_group
import cross_rules
import engine

NAMES = (
    "_column_total",
    "_excluded_note",
    "_filtered_rows",
    "_filter_note",
    "_group_rows",
    "_report_group_failures",
    "_zero_filter_failure",
    "_expected_group_failures",
    "_evaluate_group_rule",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(cross_group, name)
        assert getattr(cross_aggregate, name) is leaf
        assert getattr(cross_rules, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_aggregate():
    code = (
        "import sys; import cross_group; "
        "assert 'cross_aggregate' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_group_rule_round_trip():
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
    checks, skipped, filtered = cross_group._evaluate_group_rule(
        rule, rows, columns, headers, violations, "error")
    assert (checks, skipped, filtered) == (2, 0, 0)
    assert len(violations) == 1
    assert violations[0]["group"] == "South"
    total, excluded = cross_group._column_total(
        rows, "amount", "number")
    assert total == Decimal("13")
    assert excluded == 0


def test_expected_group_presence_round_trip():
    rule = {"kind": "group_count_band", "group_by": "site",
            "expected_groups": ["North", "East"]}
    failures, checks = cross_group._expected_group_failures(
        rule, {"North"}, 0, 2)
    assert checks == 2
    assert len(failures) == 1
    assert "East" in failures[0][0]
    groups, skipped = cross_group._group_rows(
        [{"site": "North"}, {"site": ""}],
        "site", {"type": "string"})
    assert sorted(groups) == ["North"]
    assert skipped == 1
