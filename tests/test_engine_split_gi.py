"""Track GI pins: contract validation extracted from engine."""

import subprocess
import sys

import pytest

import contract_validation
import engine

MOVED = [
    "DATE_FORMATS", "MAX_ALIASES", "MAX_ALIAS_TEXT", "MAX_ALLOWED",
    "MAX_ALLOWED_TEXT", "MAX_COLUMN_NAME", "MAX_COLUMNS",
    "MAX_FILENAME", "MAX_LIMIT", "MAX_NAME", "SEVERITY_RULES",
    "TYPES", "_semantic_column", "column_rule_severity",
    "contracts_semantically_equal", "shorten", "validate_contract",
]


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(engine, name) is getattr(contract_validation, name)
    assert engine.MAX_COLUMNS == 100
    assert engine.MAX_VIOLATIONS == 5_000
    assert engine.WARNING_SCORE_WEIGHT == 0.25


def test_leaf_imports_without_engine():
    code = (
        "import sys; import contract_validation; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_validate_contract_round_trip():
    contract = {"columns": [
        {"name": "email", "type": "email", "required": True},
        {"name": "amount", "type": "number", "min": 0},
    ]}
    engine.validate_contract(contract, name="Client file")
    with pytest.raises(ValueError):
        engine.validate_contract({"columns": [{"name": "x", "type": "blob"}]})
    with pytest.raises(ValueError):
        engine.validate_contract(contract, name="x" * 121)


def test_severity_shorten_and_semantic_equality():
    column = {"severity": "warning",
              "severity_rules": {"required": "error"}}
    assert engine.column_rule_severity(column, "required") == "error"
    assert engine.column_rule_severity(column, "type") == "warning"
    assert engine.column_rule_severity({}, "type") == "error"
    assert engine.shorten("abcdef", 5).endswith("[truncated]")
    assert engine.shorten("abc", 5) == "abc"
    first = {"columns": [{"name": "a", "allowed": ["x", "y"]}]}
    second = {"columns": [{"name": "a", "allowed": ["y", "x"]}]}
    assert engine.contracts_semantically_equal(first, second)
    changed = {"columns": [{"name": "a", "allowed": ["x"]}]}
    assert not engine.contracts_semantically_equal(first, changed)
