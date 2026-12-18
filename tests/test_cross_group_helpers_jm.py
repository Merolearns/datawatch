"""Track JM pins: shared aggregate helpers live in cross_group_helpers."""

import subprocess
import sys
from decimal import Decimal

import cross_aggregate
import cross_group
import cross_group_helpers
import cross_rules
import engine

NAMES = (
    "_column_total",
    "_excluded_note",
    "_filtered_rows",
    "_filter_note",
    "_group_rows",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(cross_group_helpers, name)
        assert getattr(cross_group, name) is leaf
        assert getattr(cross_aggregate, name) is leaf
        assert getattr(cross_rules, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_group():
    code = (
        "import sys; import cross_group_helpers; "
        "assert 'cross_group' not in sys.modules; "
        "assert 'cross_aggregate' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_total_and_filter_round_trip():
    rows = [
        {"site": "North", "amount": "5"},
        {"site": "North", "amount": ""},
        {"site": "South", "amount": "3"},
        {"site": "", "amount": "9"},
    ]
    total, excluded = cross_group_helpers._column_total(
        rows, "amount", "number")
    assert total == Decimal("17")
    assert excluded == 1
    assert "1 blank or invalid amount cell was" in (
        cross_group_helpers._excluded_note(1, "amount"))
    assert cross_group_helpers._excluded_note(0, "amount") == ""
    columns = {"site": {"name": "site", "type": "string"}}
    headers = {"site": "site"}
    rule = {"filter_column": "site", "filter_values": ["North"]}
    matched, filtered, skipped = cross_group_helpers._filtered_rows(
        rule, rows, columns, headers)
    assert [index for index, _ in matched] == [0, 1]
    assert (filtered, skipped) == (1, 1)
    assert "1 row did not match" in cross_group_helpers._filter_note(
        rule, filtered, len(matched))
    assert cross_group_helpers._filter_note({}, 0) == ""


def test_group_rows_and_resident_round_trip():
    groups, skipped = cross_group_helpers._group_rows(
        [{"site": "North"}, {"site": "North"}, {"site": ""}],
        "site", {"type": "string"})
    assert len(groups["North"]) == 2
    assert skipped == 1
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
