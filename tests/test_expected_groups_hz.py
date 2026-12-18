"""Track HZ: expected groups and lists in expected_groups."""

import subprocess
import sys

import pytest

import cross_rules
import cross_validation
import engine
import expected_groups

MOVED = [
    "_validate_expected_groups", "_validate_expected_lists",
    "expected_group_renames", "group_values_problem",
]


def test_moved_names_identical():
    assert len(MOVED) == 4
    for name in MOVED:
        assert getattr(cross_validation, name) is getattr(
            expected_groups, name), name
        assert getattr(cross_rules, name) is getattr(
            expected_groups, name), name
        assert getattr(engine, name) is getattr(
            expected_groups, name), name


def test_leaf_imports_without_cross_validation():
    code = (
        "import sys; import expected_groups; "
        "assert 'cross_validation' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_expected_validation_round_trip():
    columns = [{"name": "location", "type": "string"}]
    contract = {"columns": columns,
                "expected_lists": {"sites": ["North", "South"]}}
    assert expected_groups._validate_expected_lists(contract) is None
    rule = {"kind": "group_count_band", "group_by": "location",
            "expected_list": "sites"}
    assert expected_groups._validate_expected_groups(
        rule, columns, contract) is None
    bad = {"kind": "group_count_band", "group_by": "location",
           "expected_groups": ["North", "North"]}
    with pytest.raises(ValueError, match="different values"):
        engine._validate_expected_groups(bad, columns, contract)
    assert expected_groups.group_values_problem(["North"]) is False


def test_expected_group_renames_round_trip():
    contract = {
        "columns": [{"name": "location", "type": "string"}],
        "cross_rules": [{
            "kind": "group_count_band", "group_by": "location",
            "min_rows": 1, "expected_groups": ["North", "South"],
        }],
    }
    rows = [{"location": "Nroth"}, {"location": "South"}]
    headers = {"location": "location"}
    assert expected_groups.expected_group_renames(
        contract, rows, headers) == [{
            "list_name": None, "rule_index": 0,
            "group_by": "location", "expected": "North",
            "arrived": "Nroth",
        }]
    clean = [{"location": "North"}, {"location": "South"}]
    assert engine.expected_group_renames(
        contract, clean, headers) == []
