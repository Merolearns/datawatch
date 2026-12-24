"""Track OD pins: cross-rule form readers and rule options.

The shared form field readers (_form_field, _form_lines,
_form_tolerance) and the per-rule option attachment
(_attach_rule_options) moved from builder_cross_parse.py into
the leaf module builder_cross_options.py. builder_cross_parse
re-exports every moved name identically, so the parser chain
through builder_cross_forms, builder_forms, builder_routes,
and app is unchanged.
"""

import pickle
import subprocess
import sys

import builder_cross_forms
import builder_cross_options
import builder_cross_parse
import builder_forms
import builder_routes


class _Form:
    def __init__(self, data):
        self._data = data

    def getlist(self, key):
        return list(self._data.get(key, []))


def test_moved_names_identical_across_modules():
    for name in (
        "_form_field", "_form_lines", "_form_tolerance",
        "_attach_rule_options",
    ):
        assert getattr(builder_cross_parse, name) is getattr(
            builder_cross_options, name
        ), name
    parser = builder_cross_options.__name__ and (
        builder_cross_parse._parse_cross_rules_form
    )
    assert builder_cross_forms._parse_cross_rules_form is parser
    assert builder_forms._parse_cross_rules_form is parser
    assert builder_routes._parse_cross_rules_form is parser
    assert parser.__module__ == "builder_cross_parse"
    assert (
        builder_cross_options._attach_rule_options.__module__
        == "builder_cross_options"
    )


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import builder_cross_options, sys; "
        "bad = [m for m in ('builder_cross_parse', "
        "'builder_cross_forms', 'builder_forms', 'builder_routes', "
        "'app') if m in sys.modules]; "
        "assert not bad, bad"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_readers_round_trip():
    field = builder_cross_options._form_field
    lines = builder_cross_options._form_lines
    tolerance = builder_cross_options._form_tolerance
    assert field(["  amt "], 0) == "amt"
    assert field(["amt"], 3) == ""
    assert field([], 0) == ""
    assert lines(["paid\nopen, late\n\n"], 0) == ["paid", "open, late"]
    assert lines(["x"], 1) == []
    assert tolerance([""], 0, "tolerance") == (None, None)
    assert tolerance(["2.5"], 0, "tolerance") == (2.5, None)
    assert tolerance(["abc"], 0, "tolerance") == (
        None, "Cross-field rule tolerance must be a number."
    )
    assert tolerance(["inf"], 0, "expected total") == (
        None, "Cross-field rule expected total must be a finite number."
    )


def test_attach_rule_options_round_trip():
    attach = builder_cross_options._attach_rule_options
    rule = {"kind": "sum_equals", "column": "amt", "expected": 5.0}
    error = attach(
        rule, 0, ["status"], ["paid\nopen"], [], [], [], ["warning"]
    )
    assert error is None
    assert rule["filter_column"] == "status"
    assert rule["filter_values"] == ["paid", "open"]
    assert rule["severity"] == "warning"

    rule = {"kind": "date_order", "left": "a", "right": "b"}
    error = attach(rule, 0, ["status"], ["paid"], [], [], [], [])
    assert error == (
        "Only sum, balance, total band, and grouped rules can "
        "count filtered rows; clear the filter fields on this rule."
    )

    rule = {"kind": "group_unique", "column": "inv", "group_by": "c"}
    error = attach(rule, 0, [], [], ["A\nB"], [], ["yes"], [])
    assert error is None
    assert rule["expected_groups"] == ["A", "B"]
    assert rule["strict_groups"] is True

    rule = {"kind": "group_unique", "column": "inv", "group_by": "c"}
    error = attach(rule, 0, [], [], ["A"], ["named"], [], [])
    assert error == (
        "A grouped rule takes its expected groups from one place: "
        "the typed list or a named list, not both. Clear one of them."
    )

    rule = {"kind": "compare", "left": "a", "op": ">", "right": "b"}
    error = attach(rule, 0, [], [], [], [], [], ["fatal"])
    assert error == (
        "Cross-field rule severity must be error or warning."
    )


def test_parser_round_trip_through_moved_helpers():
    parse = builder_cross_parse._parse_cross_rules_form
    rules, error = parse(_Form({
        "rule_kind": ["group_unique"],
        "rule_left": ["invoice"],
        "rule_right": ["client"],
        "rule_expected_groups": ["Acme\nGlobex"],
        "rule_strict_groups": ["yes"],
        "rule_severity": ["warning"],
    }))
    assert error is None
    assert rules == [{
        "kind": "group_unique", "column": "invoice",
        "group_by": "client", "expected_groups": ["Acme", "Globex"],
        "strict_groups": True, "severity": "warning",
    }]

    rules, error = parse(_Form({
        "rule_kind": ["compare"],
        "rule_left": ["a"], "rule_op": [">"], "rule_right": ["b"],
        "rule_tolerance": ["abc"],
    }))
    assert rules is None
    assert error == "Cross-field rule tolerance must be a number."

    rules, error = parse(_Form({
        "rule_kind": [""], "rule_tolerance": ["1.5"],
    }))
    assert rules is None
    assert error == (
        "One cross-field rule row is unfinished: pick its kind, "
        "or clear its numbers and trigger value."
    )


def test_pickle_by_leaf_path_and_old_path():
    for name in (
        "_form_field", "_form_lines", "_form_tolerance",
        "_attach_rule_options",
    ):
        fn = getattr(builder_cross_options, name)
        assert pickle.loads(pickle.dumps(fn)) is fn
        old_path = f"cbuilder_cross_parse\n{name}\n.".encode()
        assert pickle.loads(old_path) is fn


def test_leaf_is_patch_target_for_option_attachment(monkeypatch):
    monkeypatch.setattr(
        builder_cross_options, "_form_lines", lambda values, i: ["X"]
    )
    rule = {"kind": "date_order", "left": "a", "right": "b"}
    error = builder_cross_options._attach_rule_options(
        rule, 0, [], [], [], [], [], []
    )
    # The patched _form_lines makes the filter values non-empty,
    # so the filter branch fires first: proof the leaf patch
    # governs the attachment's behavior.
    assert error == (
        "Only sum, balance, total band, and grouped rules can "
        "count filtered rows; clear the filter fields on this rule."
    )
