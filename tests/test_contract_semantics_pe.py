"""Track PE pins: semantic contract comparison lives in
contract_semantics.py; contract_validation and engine re-export
both names identically, and comparison behavior is unchanged.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import contract_semantics
import contract_validation
import engine

ROOT = Path(__file__).resolve().parent.parent


def test_identity_across_modules():
    assert (
        contract_semantics._semantic_column
        is contract_validation._semantic_column
        is engine._semantic_column
    )
    assert (
        contract_semantics.contracts_semantically_equal
        is contract_validation.contracts_semantically_equal
        is engine.contracts_semantically_equal
    )


def test_leaf_imports_nothing_heavy():
    code = (
        "import sys\n"
        "import contract_semantics\n"
        "assert 'contract_validation' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    blob = pickle.dumps(contract_semantics.contracts_semantically_equal)
    assert pickle.loads(blob) is contract_semantics.contracts_semantically_equal
    old = b"ccontract_validation\ncontracts_semantically_equal\n."
    assert (
        pickle.loads(old)
        is contract_validation.contracts_semantically_equal
    )
    old_col = b"ccontract_validation\n_semantic_column\n."
    assert pickle.loads(old_col) is contract_validation._semantic_column


def test_semantic_column_drops_explicit_defaults():
    column = {
        "name": "email",
        "type": "string",
        "required": False,
        "unique": False,
        "severity": "error",
        "pattern": None,
        "aliases": [],
    }
    assert contract_semantics._semantic_column(column) == {"name": "email"}


def test_semantic_column_non_dict_passthrough():
    assert contract_semantics._semantic_column("raw") == "raw"
    assert contract_semantics._semantic_column(None) is None


def test_semantic_column_allowed_sorted_and_deduped():
    column = {"name": "s", "allowed": ["b", "a", "b"]}
    assert contract_semantics._semantic_column(column) == {
        "name": "s", "allowed": ["a", "b"],
    }
    empty = {"name": "s", "allowed": []}
    assert contract_semantics._semantic_column(empty) == {"name": "s"}


def test_semantic_column_severity_rules_matching_base_dropped():
    column = {"name": "s", "severity_rules": {"type": "error"}}
    assert contract_semantics._semantic_column(column) == {"name": "s"}
    kept = {
        "name": "s",
        "severity": "warning",
        "severity_rules": {"type": "error", "range": "warning"},
    }
    assert contract_semantics._semantic_column(kept) == {
        "name": "s",
        "severity": "warning",
        "severity_rules": {"type": "error"},
    }


def test_equal_despite_cosmetic_spelling():
    first = {"columns": [{"name": "a", "allowed": ["x", "y"]}]}
    second = {
        "columns": [
            {
                "name": "a",
                "type": "string",
                "required": False,
                "allowed": ["y", "x", "x"],
            }
        ],
        "cross_rules": [],
    }
    assert contract_semantics.contracts_semantically_equal(first, second)


def test_not_equal_on_real_change():
    base = {"columns": [{"name": "n", "type": "integer", "min": 1}]}
    changed_min = {"columns": [{"name": "n", "type": "integer", "min": 2}]}
    changed_type = {"columns": [{"name": "n", "type": "number", "min": 1}]}
    extra = {
        "columns": [
            {"name": "n", "type": "integer", "min": 1},
            {"name": "m"},
        ]
    }
    assert not contract_semantics.contracts_semantically_equal(
        base, changed_min)
    assert not contract_semantics.contracts_semantically_equal(
        base, changed_type)
    assert not contract_semantics.contracts_semantically_equal(base, extra)


def test_column_order_is_significant():
    first = {"columns": [{"name": "a"}, {"name": "b"}]}
    second = {"columns": [{"name": "b"}, {"name": "a"}]}
    assert not contract_semantics.contracts_semantically_equal(first, second)


def test_non_dict_contracts_passthrough():
    equal = contract_semantics.contracts_semantically_equal
    assert equal("same", "same")
    assert not equal("one", "two")
    assert equal(None, None)


def test_missing_columns_key_normalizes_to_empty():
    assert contract_semantics.contracts_semantically_equal(
        {}, {"columns": []})
