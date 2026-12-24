"""Track PF pins: the row-wise cross-field rule loop moved from
cross_evaluate.py into cross_row_rules.py. cross_evaluate
re-exports _evaluate_row_rules identically, the driver calls it
for every row-wise rule, and judging behavior (including exact
Decimal arithmetic) is unchanged.
"""

import pickle
import subprocess
import sys

import cross_evaluate
import cross_row_rules


def test_identity_across_modules():
    assert cross_evaluate._evaluate_row_rules is (
        cross_row_rules._evaluate_row_rules
    )


def test_leaf_isolation():
    code = (
        "import sys; import cross_row_rules; "
        "assert 'cross_evaluate' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(cross_row_rules._evaluate_row_rules)
    assert b"cross_row_rules" in blob
    assert pickle.loads(blob) is cross_row_rules._evaluate_row_rules


def test_pickle_old_path_resolves_through_reexport():
    blob = b"ccross_evaluate\n_evaluate_row_rules\n."
    assert pickle.loads(blob) is cross_row_rules._evaluate_row_rules


def _contract(rule, columns):
    return {"columns": columns, "cross_rules": [rule]}


def _run(contract, rows):
    resolved = {c["name"]: c["name"] for c in contract["columns"]}
    violations = []
    result = cross_evaluate._evaluate_cross_rules(
        rows, contract, resolved, violations
    )
    return result, violations


def test_compare_round_trip():
    contract = _contract(
        {"kind": "compare", "left": "a", "right": "b", "op": "lte"},
        [{"name": "a", "type": "number"}, {"name": "b", "type": "number"}],
    )
    (checks, skipped, filtered), violations = _run(
        contract, [{"a": "5", "b": "3"}, {"a": "1", "b": "3"}]
    )
    assert (checks, skipped, filtered) == (2, 0, 0)
    assert len(violations) == 1
    assert violations[0]["rule"] == "compare"
    assert violations[0]["row"] == 1
    assert "more than" in violations[0]["message"]


def test_compare_unparseable_operand_hands_check_back():
    contract = _contract(
        {"kind": "compare", "left": "a", "right": "b", "op": "eq"},
        [{"name": "a", "type": "string"}, {"name": "b", "type": "string"}],
    )
    (checks, skipped, filtered), violations = _run(
        contract, [{"a": "x", "b": "y"}]
    )
    assert (checks, skipped, filtered) == (0, 0, 0)
    assert violations == []


def test_product_exact_decimal_arithmetic():
    contract = _contract(
        {
            "kind": "product", "left": "qty", "right": "price",
            "result": "total",
        },
        [
            {"name": "qty", "type": "number"},
            {"name": "price", "type": "number"},
            {"name": "total", "type": "number"},
        ],
    )
    (checks, _, _), violations = _run(
        contract,
        [
            {"qty": "0.1", "price": "0.2", "total": "0.02"},
            {"qty": "0.1", "price": "0.2", "total": "0.03"},
        ],
    )
    assert checks == 2
    assert len(violations) == 1
    assert violations[0]["rule"] == "product"
    assert violations[0]["row"] == 2
    assert "0.02" in violations[0]["message"]


def test_date_order_round_trip():
    contract = _contract(
        {"kind": "date_order", "left": "start", "right": "end"},
        [{"name": "start", "type": "date"}, {"name": "end", "type": "date"}],
    )
    (checks, _, _), violations = _run(
        contract,
        [
            {"start": "2026-01-02", "end": "2026-01-01"},
            {"start": "2026-01-01", "end": "2026-01-02"},
        ],
    )
    assert checks == 2
    assert len(violations) == 1
    assert violations[0]["rule"] == "date_order"
    assert violations[0]["column"] == "end"


def test_required_if_round_trip_and_blank_skip():
    contract = _contract(
        {
            "kind": "required_if", "when_column": "status",
            "column": "note", "when_value": "done",
        },
        [{"name": "status", "type": "string"}, {"name": "note", "type": "string"}],
    )
    (checks, _, _), violations = _run(
        contract,
        [
            {"status": "done", "note": ""},
            {"status": "open", "note": ""},
            {"status": "", "note": ""},
        ],
    )
    assert checks == 2
    assert len(violations) == 1
    assert violations[0]["rule"] == "required_if"
    assert violations[0]["column"] == "note"


def test_leaf_direct_matches_driver():
    rule = {"kind": "compare", "left": "a", "right": "b", "op": "gte"}
    columns = {
        "a": {"name": "a", "type": "number"},
        "b": {"name": "b", "type": "number"},
    }
    rows = [{"a": "1", "b": "2"}, {"a": "3", "b": "2"}, {"a": "", "b": "2"}]
    leaf_violations = []
    leaf_checks = cross_row_rules._evaluate_row_rules(
        rule, rows, columns, ["a", "b"], ["a", "b"],
        leaf_violations, "error",
    )
    contract = _contract(rule, list(columns.values()))
    (driver_checks, _, _), driver_violations = _run(contract, rows)
    assert leaf_checks == driver_checks == 2
    assert len(leaf_violations) == 1
    # The driver wraps the list so each entry gains the rule
    # fingerprint; the judged content is otherwise identical.
    stripped = [
        {k: v for k, v in entry.items() if k != "rule_fingerprint"}
        for entry in driver_violations
    ]
    assert leaf_violations == stripped


def test_leaf_globals_are_the_shared_helpers():
    import decimal

    fn = cross_row_rules._evaluate_row_rules
    for name in (
        "_decimal", "_exact_decimal", "_show_decimal", "_violation",
        "parse_date", "type_is_valid",
    ):
        assert fn.__globals__[name] is getattr(cross_evaluate, name)
    assert fn.__globals__["Decimal"] is decimal.Decimal


def test_driver_patch_seam_is_cross_evaluate():
    contract = _contract(
        {"kind": "compare", "left": "a", "right": "b", "op": "lte"},
        [{"name": "a", "type": "number"}, {"name": "b", "type": "number"}],
    )
    original = cross_evaluate._evaluate_row_rules
    try:
        cross_evaluate._evaluate_row_rules = lambda *args: 41
        (checks, _, _), _ = _run(contract, [{"a": "1", "b": "2"}])
        assert checks == 41
    finally:
        cross_evaluate._evaluate_row_rules = original


def test_warning_severity_carried():
    contract = _contract(
        {
            "kind": "compare", "left": "a", "right": "b", "op": "lte",
            "severity": "warning",
        },
        [{"name": "a", "type": "number"}, {"name": "b", "type": "number"}],
    )
    _, violations = _run(contract, [{"a": "9", "b": "1"}])
    assert violations[0]["severity"] == "warning"
