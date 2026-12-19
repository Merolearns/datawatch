"""Track LP pins: template/example contract builders in a leaf module.

The four builders moved verbatim from checker.py into
checker_contracts.py. checker re-exports every name identically, so
callers are unchanged. checker_contracts is canonical for patching
these names.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import checker
import checker_contracts


MOVED = (
    "template_required_columns",
    "template_contract",
    "example_contract",
    "_entry",
)


def test_moved_names_reexported_identically():
    for name in MOVED:
        assert getattr(checker, name) is getattr(checker_contracts, name)
    assert checker_contracts.TEMPLATES is checker.TEMPLATES
    assert checker_contracts.EXAMPLES is checker.EXAMPLES


def test_leaf_does_not_import_checker():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import checker_contracts; "
        "assert 'checker' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60,
    )


def test_template_contract_round_trip():
    full = checker_contracts.template_contract("shopify-products")
    assert full["name"] == checker.TEMPLATES["shopify-products"]["name"]
    assert [c["name"] for c in full["columns"]] == [
        c["name"] for c in checker.TEMPLATES["shopify-products"]["columns"]
    ]
    # The contract is a fresh copy: editing it leaves the template alone.
    full["columns"][0]["name"] = "changed"
    assert (
        checker.TEMPLATES["shopify-products"]["columns"][0]["name"]
        != "changed"
    )
    required = checker_contracts.template_contract(
        "shopify-products", "required")
    assert [c["name"] for c in required["columns"]] == [
        c["name"]
        for c in checker_contracts.template_required_columns(
            "shopify-products")
    ]
    assert 0 < len(required["columns"]) < len(full["columns"])
    # Klaviyo requires no single column, so no required contract exists.
    assert checker_contracts.template_contract("klaviyo-list", "required") is None
    assert checker_contracts.template_contract("no-such-slug") is None
    assert checker_contracts.template_contract("shopify-products", "bogus") is None


def test_example_contract_round_trip():
    contract = checker_contracts.example_contract("invoice-register")
    assert contract["name"].endswith(" (example)")
    source = checker.EXAMPLES["invoice-register"]
    assert [c["name"] for c in contract["columns"]] == [
        c["name"] for c in source["columns"]
    ]
    assert contract["cross_rules"] == source["cross_rules"]
    assert contract["cross_rules"] is not source["cross_rules"]
    plain = checker_contracts.example_contract("payroll-hours")
    assert "cross_rules" not in plain
    assert checker_contracts.example_contract("no-such-slug") is None


def test_entry_and_required_columns_round_trip():
    assert (
        checker_contracts._entry("shopify-products")
        is checker.TEMPLATES["shopify-products"]
    )
    assert (
        checker_contracts._entry("payroll-hours")
        is checker.EXAMPLES["payroll-hours"]
    )
    assert checker_contracts._entry("no-such-slug") is None
    assert checker_contracts.template_required_columns("no-such-slug") is None
    assert checker_contracts.template_required_columns("klaviyo-list") == []


def test_moved_name_pickle_by_leaf_path():
    func = checker_contracts.template_contract
    assert pickle.loads(pickle.dumps(func)) is func
