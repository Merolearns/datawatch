"""Track RF pins: per-kind cross-rule construction leaf.

builder_cross_parse_kinds._build_cross_rule holds the per-kind
branch chain extracted from builder_cross_parse._parse_cross_rules_form.
These pins cover the re-export identity, the leaf isolation, the
pickle paths, a round trip for every rule kind through the full
parser, the exact error wording of the moved branches, and the
patch seams in both directions.
"""

import pickle
import subprocess
import sys

import builder_cross_forms
import builder_cross_parse
import builder_cross_parse_kinds


class _Form:
    """Minimal stand-in for the builder form: getlist only."""

    def __init__(self, **lists):
        self._lists = lists

    def getlist(self, name):
        return list(self._lists.get(name, []))


def _parse(form):
    return builder_cross_parse._parse_cross_rules_form(form)


def test_leaf_reexport_identity():
    leaf = builder_cross_parse_kinds._build_cross_rule
    assert builder_cross_parse._build_cross_rule is leaf


def test_parser_identity_chain_unchanged():
    parser = builder_cross_parse._parse_cross_rules_form
    assert builder_cross_forms._parse_cross_rules_form is parser


def test_leaf_module_home():
    fn = builder_cross_parse_kinds._build_cross_rule
    assert fn.__module__ == "builder_cross_parse_kinds"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import builder_cross_parse_kinds\n"
        "assert 'builder_cross_parse' not in sys.modules\n"
        "assert 'builder_cross_forms' not in sys.modules\n"
        "assert 'builder_forms' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path():
    fn = builder_cross_parse_kinds._build_cross_rule
    assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    old_path = b"cbuilder_cross_forms\n_parse_cross_rules_form\n."
    fn = pickle.loads(old_path)
    assert fn is builder_cross_parse._parse_cross_rules_form


def test_leaf_direct_round_trip():
    field = builder_cross_parse._form_field
    tolerance = builder_cross_parse._form_tolerance
    rule, error = builder_cross_parse_kinds._build_cross_rule(
        "date_order", 0, field, tolerance,
        lefts=["start"], ops=[], rights=["end"], results=[],
        tolerances=[], relatives=[], when_values=[], expecteds=[],
        minimums=[], maximums=[],
    )
    assert error is None
    assert rule == {
        "kind": "date_order", "left": "start", "right": "end",
    }


def test_round_trip_date_order():
    rules, error = _parse(_Form(
        rule_kind=["date_order"], rule_left=["start"],
        rule_right=["end"],
    ))
    assert error is None
    assert rules == [
        {"kind": "date_order", "left": "start", "right": "end"},
    ]


def test_round_trip_compare_with_tolerance():
    rules, error = _parse(_Form(
        rule_kind=["compare"], rule_left=["price"],
        rule_op=[">="], rule_right=["floor"],
        rule_tolerance=["0.5"],
    ))
    assert error is None
    assert rules == [{
        "kind": "compare", "left": "price", "op": ">=",
        "right": "floor", "tolerance": 0.5,
    }]


def test_round_trip_product_with_relative_tolerance():
    rules, error = _parse(_Form(
        rule_kind=["product"], rule_left=["qty"],
        rule_right=["price"], rule_result=["total"],
        rule_tolerance=["0.01"], rule_relative_tolerance=["0.05"],
    ))
    assert error is None
    assert rules == [{
        "kind": "product", "left": "qty", "right": "price",
        "result": "total", "tolerance": 0.01,
        "relative_tolerance": 0.05,
    }]


def test_round_trip_required_if():
    rules, error = _parse(_Form(
        rule_kind=["required_if"], rule_left=["status"],
        rule_when_value=["paid"], rule_right=["receipt"],
    ))
    assert error is None
    assert rules == [{
        "kind": "required_if", "when_column": "status",
        "when_value": "paid", "column": "receipt",
    }]


def test_round_trip_sum_equals_with_expected():
    rules, error = _parse(_Form(
        rule_kind=["sum_equals"], rule_left=["amount"],
        rule_expected=["100"], rule_tolerance=["0.25"],
    ))
    assert error is None
    assert rules == [{
        "kind": "sum_equals", "column": "amount",
        "expected": 100.0, "tolerance": 0.25,
    }]


def test_round_trip_sum_equals_column_spelling():
    rules, error = _parse(_Form(
        rule_kind=["sum_equals_column"], rule_left=["amount"],
        rule_right=["stated_total"],
    ))
    assert error is None
    assert rules == [{
        "kind": "sum_equals", "column": "amount",
        "expected_column": "stated_total",
    }]


def test_round_trip_balance():
    rules, error = _parse(_Form(
        rule_kind=["balance"], rule_left=["debits"],
        rule_right=["credits"],
    ))
    assert error is None
    assert rules == [
        {"kind": "balance", "left": "debits", "right": "credits"},
    ]


def test_round_trip_total_band():
    rules, error = _parse(_Form(
        rule_kind=["total_band"], rule_left=["amount"],
        rule_min=["10"], rule_max=["500"],
    ))
    assert error is None
    assert rules == [{
        "kind": "total_band", "column": "amount",
        "min": 10.0, "max": 500.0,
    }]


def test_round_trip_row_count_band():
    rules, error = _parse(_Form(
        rule_kind=["row_count_band"], rule_min=["2"],
        rule_max=["40"],
    ))
    assert error is None
    assert rules == [{
        "kind": "row_count_band", "min_rows": 2, "max_rows": 40,
    }]


def test_round_trip_group_unique():
    rules, error = _parse(_Form(
        rule_kind=["group_unique"], rule_left=["invoice"],
        rule_right=["client"],
    ))
    assert error is None
    assert rules == [{
        "kind": "group_unique", "column": "invoice",
        "group_by": "client",
    }]


def test_round_trip_group_sum_equals_with_expected():
    rules, error = _parse(_Form(
        rule_kind=["group_sum_equals"], rule_left=["amount"],
        rule_right=["client"], rule_expected=["250"],
    ))
    assert error is None
    assert rules == [{
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "client", "expected": 250.0,
    }]


def test_round_trip_group_sum_equals_column_spelling():
    rules, error = _parse(_Form(
        rule_kind=["group_sum_equals_column"],
        rule_left=["amount"], rule_right=["client"],
        rule_result=["stated_subtotal"],
    ))
    assert error is None
    assert rules == [{
        "kind": "group_sum_equals", "column": "amount",
        "group_by": "client", "expected_column": "stated_subtotal",
    }]


def test_round_trip_group_count_band():
    rules, error = _parse(_Form(
        rule_kind=["group_count_band"], rule_left=["client"],
        rule_min=["1"], rule_max=["12"],
    ))
    assert error is None
    assert rules == [{
        "kind": "group_count_band", "group_by": "client",
        "min_rows": 1, "max_rows": 12,
    }]


def test_error_sum_equals_needs_expected_total():
    rules, error = _parse(_Form(
        rule_kind=["sum_equals"], rule_left=["amount"],
    ))
    assert rules is None
    assert error == (
        "A sum rule needs its expected total; type it, "
        "or pick the sum-equals-total-column kind."
    )


def test_error_group_sum_equals_needs_subtotal():
    rules, error = _parse(_Form(
        rule_kind=["group_sum_equals"], rule_left=["amount"],
        rule_right=["client"],
    ))
    assert rules is None
    assert error == (
        "A group sum rule needs the subtotal every "
        "group must reach; type it, or pick the "
        "group-sum-to-subtotal-column kind."
    )


def test_error_row_count_band_whole_number():
    rules, error = _parse(_Form(
        rule_kind=["row_count_band"], rule_min=["two"],
    ))
    assert rules is None
    assert error == (
        "Cross-field rule minimum rows must be a whole number."
    )


def test_error_group_count_band_whole_number():
    rules, error = _parse(_Form(
        rule_kind=["group_count_band"], rule_left=["client"],
        rule_max=["many"],
    ))
    assert rules is None
    assert error == (
        "Cross-field rule maximum rows per group must be a "
        "whole number."
    )


def test_error_compare_tolerance_must_be_number():
    rules, error = _parse(_Form(
        rule_kind=["compare"], rule_left=["price"],
        rule_op=[">="], rule_right=["floor"],
        rule_tolerance=["abc"],
    ))
    assert rules is None
    assert error == "Cross-field rule tolerance must be a number."


def test_parser_binding_patch_intercepts(monkeypatch):
    def sentinel(*args, **kwargs):
        return None, "sentinel stop"

    monkeypatch.setattr(
        builder_cross_parse, "_build_cross_rule", sentinel,
    )
    rules, error = _parse(_Form(
        rule_kind=["date_order"], rule_left=["a"],
        rule_right=["b"],
    ))
    assert rules is None
    assert error == "sentinel stop"


def test_leaf_binding_patch_does_not_reach_parser(monkeypatch):
    def sentinel(*args, **kwargs):
        return None, "sentinel stop"

    monkeypatch.setattr(
        builder_cross_parse_kinds, "_build_cross_rule", sentinel,
    )
    rules, error = _parse(_Form(
        rule_kind=["date_order"], rule_left=["a"],
        rule_right=["b"],
    ))
    assert error is None
    assert rules == [
        {"kind": "date_order", "left": "a", "right": "b"},
    ]
