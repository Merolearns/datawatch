"""Track OF pins: contract import parsing leaf module.

The exported-contract JSON parser and the import name sanitizer
moved from contract_io_routes.py into contract_import_parse.py.
contract_io_routes re-exports both names identically, so the
dashboard_routes and app bindings are unchanged. These pins
cover identity across the chain, leaf isolation, the column-key
helper bindings, parse round trips and error wording, pickle
paths in both directions, and the route table.
"""

import json
import pickle
import subprocess
import sys
from pathlib import Path

import app
import builder_routes
import contract_import_parse as leaf
import contract_io_routes
import dashboard_routes
import engine

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_moved_names_identical_across_chain():
    for name in ("_parse_contract_import", "_sanitize_contract_name"):
        leaf_fn = getattr(leaf, name)
        assert getattr(contract_io_routes, name) is leaf_fn
        assert getattr(dashboard_routes, name) is leaf_fn
        assert getattr(app, name) is leaf_fn


def test_leaf_binds_builder_routes_column_keys():
    assert leaf._CONTRACT_COLUMN_KEYS is builder_routes._CONTRACT_COLUMN_KEYS
    assert leaf._keep_contract_key is builder_routes._keep_contract_key
    assert (
        contract_io_routes._CONTRACT_COLUMN_KEYS
        is leaf._CONTRACT_COLUMN_KEYS
    )


def test_leaf_imports_without_resident_modules():
    code = (
        "import sys\n"
        "import contract_import_parse\n"
        "assert 'contract_io_routes' not in sys.modules\n"
        "assert 'dashboard_routes' not in sys.modules\n"
        "assert 'app' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_sanitize_contract_name_round_trip():
    sanitize = leaf._sanitize_contract_name
    assert sanitize("  hello\x01world\x7f  ") == "helloworld"
    assert sanitize("Plain name") == "Plain name"
    long_name = sanitize("x" * (engine.MAX_NAME + 10))
    assert len(long_name) == engine.MAX_NAME
    assert sanitize(123) is None
    assert sanitize(None) is None
    assert sanitize("") is None
    assert sanitize("   ") is None


def test_parse_valid_export_envelope_round_trip():
    payload = {
        "format": contract_io_routes.CONTRACT_EXPORT_FORMAT,
        "version": 1,
        "name": "Vendor invoices",
        "contract": {
            "name": "Vendor invoices",
            "columns": [
                {"name": "amount", "type": "number",
                 "required": True, "bogus": "dropped"},
                {"name": "note"},
            ],
        },
    }
    contract, error = leaf._parse_contract_import(json.dumps(payload))
    assert error is None
    assert contract["name"] == "Vendor invoices"
    columns = contract["columns"]
    assert [c["name"] for c in columns] == ["amount", "note"]
    assert "bogus" not in columns[0]
    assert columns[0]["required"] is True
    assert columns[0]["unique"] is False
    assert columns[1]["type"] == "string"


def test_parse_bare_contract_object():
    payload = {"columns": [{"name": "only"}]}
    contract, error = leaf._parse_contract_import(json.dumps(payload))
    assert error is None
    assert contract["name"] == "Imported contract"
    assert contract["columns"][0]["name"] == "only"


def test_parse_error_wording_unchanged():
    contract, error = leaf._parse_contract_import("not json {")
    assert contract is None
    assert error == "That is not valid JSON."
    contract, error = leaf._parse_contract_import("[1, 2]")
    assert contract is None
    assert error == "Contract JSON must be an object."
    contract, error = leaf._parse_contract_import(
        json.dumps({"contract": {"columns": []}}))
    assert contract is None
    assert error == "A contract needs at least one column."
    contract, error = leaf._parse_contract_import(
        json.dumps({"contract": {"columns": ["nope"]}}))
    assert contract is None
    assert error == "Invalid contract column."


def test_parse_refuses_rule_with_unknown_field():
    payload = {
        "name": "Rules",
        "contract": {
            "columns": [{"name": "a"}, {"name": "b"}],
            "cross_rules": [
                {"kind": "date_order", "bogus_field": 1},
            ],
        },
    }
    contract, error = leaf._parse_contract_import(json.dumps(payload))
    assert contract is None
    assert error is not None
    assert "could not be imported" in error


def test_pickle_by_leaf_path_and_old_path_resolution():
    for name in ("_parse_contract_import", "_sanitize_contract_name"):
        fn = getattr(leaf, name)
        blob = pickle.dumps(fn)
        assert b"contract_import_parse" in blob
        assert pickle.loads(blob) is fn
        old_blob = (
            b"ccontract_io_routes\n"
            + name.encode("ascii")
            + b"\n."
        )
        assert pickle.loads(old_blob) is fn


def test_route_table_unchanged():
    rules = list(app.app.url_map.iter_rules())
    assert len(rules) == 110
    endpoints = {rule.endpoint for rule in rules}
    assert "dataset_contract_export" in endpoints
    assert "dataset_contract_import" in endpoints
