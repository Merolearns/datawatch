"""Track HL pins: contract inference lives in checker_inference."""

import subprocess
import sys

import checker
import checker_inference

NAMES = [
    "_identity_column", "apply_suggestions", "infer_contract",
    "suggest_checks",
]


def test_identity_across_checker_and_leaf():
    for name in NAMES:
        assert getattr(checker, name) is getattr(checker_inference, name), name


def test_leaf_imports_without_checker():
    code = (
        "import sys; import checker_inference; "
        "assert 'checker' not in sys.modules; "
        "assert checker_inference._identity_column('order_id'); "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_infer_and_suggest_round_trip():
    header = ["order_id", "amount", "note"]
    rows = [["1", "5", "a"], ["1", "-2", ""], ["2", "3", "b"]]
    contract = checker.infer_contract("t", header, rows)
    by_name = {c["name"]: c for c in contract["columns"]}
    assert by_name["order_id"]["type"] == "integer"
    assert by_name["amount"]["type"] == "integer"
    got = [
        (s["column"], s["rule"])
        for s in checker.suggest_checks(header, rows, contract)
    ]
    assert ("amount", "min") in got
    assert ("order_id", "unique") in got


def test_apply_suggestions_round_trip():
    header = ["amount"]
    rows = [["5"], ["-2"], ["3"]]
    contract = checker.infer_contract("t", header, rows)
    suggestions = checker.suggest_checks(header, rows, contract)
    updated, labels = checker.apply_suggestions(
        contract, suggestions, list(range(len(suggestions)))
    )
    assert updated["columns"][0]["min"] == 0
    assert labels == [s["label"] for s in suggestions]
    unchanged, none_labels = checker.apply_suggestions(
        contract, suggestions, [99, -1]
    )
    assert unchanged["columns"][0]["min"] is None
    assert none_labels == []
