"""Track FX: validation and descriptions in cross_validation."""

import subprocess
import sys

import pytest

import cross_rules
import cross_validation
import engine

MOVED = [
    "_band_words", "_describe_cross_rule", "_expected_group_words",
    "_filter_words", "_require_numeric", "_summary_groups",
    "_validate_aggregate_value", "_validate_band",
    "_validate_cross_rules", "_validate_expected_groups",
    "_validate_expected_lists", "_validate_filter",
    "_validate_tolerance", "describe_cross_rule",
    "expected_group_renames", "group_values_problem",
]


def test_moved_names_identical():
    assert len(MOVED) == 16
    for name in MOVED:
        assert getattr(cross_rules, name) is getattr(
            cross_validation, name), name
        assert getattr(engine, name) is getattr(
            cross_validation, name), name


def test_leaf_imports_without_cross_rules():
    code = (
        "import sys; import cross_validation; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_validation_round_trip():
    columns = [{"name": "a", "type": "number"},
               {"name": "b", "type": "number"}]
    rule = {"kind": "compare", "left": "a", "op": "lte",
            "right": "b"}
    contract = {"columns": columns, "cross_rules": [rule]}
    assert cross_validation._validate_cross_rules(
        contract, columns) is None
    bad = {"cross_rules": [{"kind": "compare", "left": "a",
                            "op": "lte", "right": "nope"}]}
    with pytest.raises(ValueError, match="unknown column"):
        engine._validate_cross_rules(bad, columns)


def test_description_and_group_values_round_trip():
    rule = {"kind": "compare", "left": "a", "op": "lte",
            "right": "b"}
    assert cross_validation.describe_cross_rule(rule) == (
        "a at most b")
    assert engine.describe_cross_rule(rule) == "a at most b"
    assert cross_validation.group_values_problem(
        ["North", "South"]) is False
    assert cross_rules.group_values_problem(
        ["North", "North"]) is True
