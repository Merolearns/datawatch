"""Track KA: validation helpers in cross_validation_helpers."""

import subprocess
import sys

import pytest

import cross_rules
import cross_validation
import cross_validation_helpers
import engine

NAMES = (
    "_require_numeric",
    "_validate_aggregate_value",
    "_validate_band",
    "_validate_filter",
    "_validate_tolerance",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(cross_validation_helpers, name)
        assert getattr(cross_validation, name) is leaf, name
        assert getattr(cross_rules, name) is leaf, name
        assert getattr(engine, name) is leaf, name


def test_leaf_imports_without_resident():
    code = (
        "import sys; import cross_validation_helpers; "
        "assert 'cross_validation' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_tolerance_band_numeric_round_trip():
    cross_validation_helpers._validate_tolerance(
        {"tolerance": 0.5}, "tolerance", 10)
    with pytest.raises(ValueError):
        cross_validation_helpers._validate_tolerance(
            {"tolerance": -1}, "tolerance", 10)
    cross_validation_helpers._validate_band(
        {"min": 1, "max": 5}, "min", "max", "Total band rule")
    with pytest.raises(ValueError):
        cross_validation_helpers._validate_band(
            {"min": 9, "max": 5}, "min", "max", "Total band rule")
    cross_validation_helpers._require_numeric(
        {"amount": "number"}, ["amount"], "Sum rule")
    with pytest.raises(ValueError):
        cross_validation_helpers._require_numeric(
            {"name": "string"}, ["name"], "Sum rule")


def test_filter_and_resident_round_trip():
    columns = [
        {"name": "amount", "type": "number"},
        {"name": "region", "type": "string", "allowed": ["north"]},
    ]
    rule = {
        "kind": "sum_equals", "column": "amount", "expected": 10,
        "filter_column": "region", "filter_values": ["north"],
    }
    cross_validation_helpers._validate_filter(rule, columns)
    with pytest.raises(ValueError):
        cross_validation_helpers._validate_filter(
            {**rule, "filter_values": ["south"]}, columns)
    assert cross_validation._validate_cross_rules(
        {"cross_rules": [rule]}, columns) is None
