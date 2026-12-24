"""Track QY: expected group validation in expected_group_validation.

The validation trio (group_values_problem, _validate_expected_lists,
_validate_expected_groups) moved from expected_groups into the leaf
expected_group_validation. expected_groups re-exports all three by
identity, and the chain through cross_validation, cross_rules, and
engine keeps pointing at the same objects. expected_group_renames
stays resident in expected_groups.
"""

import pickle
import subprocess
import sys

import pytest

import cross_rules
import cross_validation
import engine
import expected_group_validation
import expected_groups

MOVED = (
    "group_values_problem",
    "_validate_expected_lists",
    "_validate_expected_groups",
)


def test_moved_names_identity_across_chain():
    for name in MOVED:
        leaf_fn = getattr(expected_group_validation, name)
        assert getattr(expected_groups, name) is leaf_fn
        assert getattr(cross_validation, name) is leaf_fn
        assert getattr(cross_rules, name) is leaf_fn
        assert getattr(engine, name) is leaf_fn


def test_moved_names_module_home_is_leaf():
    for name in MOVED:
        assert getattr(expected_group_validation, name).__module__ == (
            "expected_group_validation"
        )


def test_renames_stays_resident_in_expected_groups():
    assert expected_groups.expected_group_renames.__module__ == (
        "expected_groups"
    )
    assert engine.expected_group_renames is (
        expected_groups.expected_group_renames
    )


def test_leaf_imports_without_expected_groups():
    code = (
        "import sys; import expected_group_validation; "
        "assert 'expected_groups' not in sys.modules; "
        "assert 'cross_validation' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(expected_group_validation, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        payload = (
            b"c" + b"expected_groups\n" + name.encode() + b"\n."
        )
        assert pickle.loads(payload) is getattr(
            expected_group_validation, name
        )


def test_group_values_problem_truth_table():
    problem = expected_group_validation.group_values_problem
    assert problem(["North"]) is False
    assert problem(["North", "South"]) is False
    assert problem([]) is True
    assert problem("North") is True
    assert problem(["North", "North"]) is True
    assert problem([" North"]) is True
    assert problem(["North "]) is True
    assert problem([""]) is True
    assert problem(["Nor\nth"]) is True
    assert problem([7]) is True
    assert problem(["x" * 201]) is True


def test_validate_expected_lists_round_trip():
    validate = expected_group_validation._validate_expected_lists
    assert validate({}) is None
    assert validate({"expected_lists": {"regions": ["North"]}}) is None
    with pytest.raises(ValueError):
        validate({"expected_lists": {"regions": []}})
    with pytest.raises(ValueError):
        validate({"expected_lists": {" bad": ["North"]}})
    with pytest.raises(ValueError):
        validate({"expected_lists": ["not-a-dict"]})


def test_validate_expected_groups_round_trip():
    validate = expected_group_validation._validate_expected_groups
    columns = [{"name": "region", "type": "string"}]
    plain = {"kind": "group_sum_equals", "group_by": "region"}
    assert validate(plain, columns, {}) is None
    embedded = dict(plain, expected_groups=["North", "South"])
    assert validate(embedded, columns, {}) is None
    named = dict(plain, expected_list="regions")
    contract = {"expected_lists": {"regions": ["North"]}}
    assert validate(named, columns, contract) is None
    with pytest.raises(ValueError):
        validate(named, columns, {})
    with pytest.raises(ValueError):
        validate(dict(plain, expected_groups=["North"],
                      expected_list="regions"), columns, contract)
    with pytest.raises(ValueError):
        validate(dict(plain, strict_groups=True), columns, {})
    with pytest.raises(ValueError):
        validate({"kind": "compare", "expected_groups": ["North"]},
                 columns, {})


def test_validate_expected_groups_dead_and_filtered_values():
    validate = expected_group_validation._validate_expected_groups
    allowed_columns = [
        {"name": "region", "type": "string",
         "allowed": ["North", "South"]},
    ]
    rule = {
        "kind": "group_unique",
        "group_by": "region",
        "expected_groups": ["East"],
    }
    with pytest.raises(ValueError):
        validate(rule, allowed_columns, {})
    filtered = {
        "kind": "group_count_band",
        "group_by": "region",
        "expected_groups": ["North", "South"],
        "filter_column": "region",
        "filter_values": ["North"],
    }
    with pytest.raises(ValueError):
        validate(filtered, [{"name": "region", "type": "string"}], {})


def test_expected_group_renames_round_trip_still_works():
    contract = {
        "columns": [{"name": "region", "type": "string"}],
        "cross_rules": [
            {
                "kind": "group_sum_equals",
                "group_by": "region",
                "column": "amount",
                "expected_groups": ["North", "South"],
            }
        ],
    }
    rows = [{"region": "North"}, {"region": "Soth"}]
    headers = {"region": "region"}
    suggestions = expected_groups.expected_group_renames(
        contract, rows, headers
    )
    assert suggestions == [
        {
            "list_name": None,
            "rule_index": 0,
            "group_by": "region",
            "expected": "South",
            "arrived": "Soth",
        }
    ]
