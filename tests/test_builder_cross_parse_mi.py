"""Track MI pins: cross-rule form parsing lives in
builder_cross_parse.

The parser moved verbatim from builder_cross_forms.py into
the leaf module builder_cross_parse.py. builder_cross_forms,
builder_forms, builder_routes, and app re-export it
identically, so callers are unchanged and the route map
stays at 110 rules.
"""

import pickle
import subprocess
import sys

from werkzeug.datastructures import MultiDict

import app as app_module
import builder_cross_forms
import builder_cross_parse
import builder_forms
import builder_routes

FIELDS = [
    "rule_kind", "rule_left", "rule_op", "rule_right",
    "rule_result", "rule_tolerance", "rule_relative_tolerance",
    "rule_when_value", "rule_expected", "rule_min", "rule_max",
    "rule_severity", "rule_filter_column", "rule_filter_values",
    "rule_expected_groups", "rule_expected_list",
    "rule_strict_groups",
]


def form_of(*rows):
    entries = []
    for row in rows:
        for key in FIELDS:
            entries.append((key, row.get(key, "")))
    return MultiDict(entries)


def test_moved_name_reexported_identically():
    leaf = builder_cross_parse._parse_cross_rules_form
    assert builder_cross_forms._parse_cross_rules_form is leaf
    assert builder_forms._parse_cross_rules_form is leaf
    assert builder_routes._parse_cross_rules_form is leaf
    assert getattr(app_module, "_parse_cross_rules_form") is leaf


def test_leaf_imports_without_builder_modules():
    code = (
        "import builder_cross_parse, sys; "
        "assert 'builder_cross_forms' not in sys.modules; "
        "assert 'builder_forms' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_cross_rule_form_round_trip():
    form = form_of(
        {
            "rule_kind": "compare", "rule_left": "clicks",
            "rule_op": "lte", "rule_right": "impressions",
            "rule_tolerance": "0.5",
        },
        {
            "rule_kind": "product", "rule_left": "qty",
            "rule_right": "price", "rule_result": "total",
            "rule_tolerance": "0.01",
            "rule_relative_tolerance": "0.02",
            "rule_severity": "warning",
        },
        {
            "rule_kind": "group_sum_equals", "rule_left": "amount",
            "rule_right": "region", "rule_expected": "100",
            "rule_filter_column": "status",
            "rule_filter_values": "paid",
            "rule_expected_groups": "north\nsouth",
            "rule_strict_groups": "yes",
        },
        {},
    )
    rules, error = builder_cross_parse._parse_cross_rules_form(form)
    assert error is None
    assert rules == [
        {
            "kind": "compare", "left": "clicks", "op": "lte",
            "right": "impressions", "tolerance": 0.5,
        },
        {
            "kind": "product", "left": "qty", "right": "price",
            "result": "total", "tolerance": 0.01,
            "relative_tolerance": 0.02, "severity": "warning",
        },
        {
            "kind": "group_sum_equals", "column": "amount",
            "group_by": "region", "expected": 100.0,
            "filter_column": "status", "filter_values": ["paid"],
            "expected_groups": ["north", "south"],
            "strict_groups": True,
        },
    ]


def test_cross_rule_form_error_cases():
    rules, error = builder_cross_parse._parse_cross_rules_form(
        form_of({"rule_tolerance": "5"}))
    assert rules is None
    assert "unfinished" in error

    rules, error = builder_cross_parse._parse_cross_rules_form(
        form_of({"rule_kind": "bogus"}))
    assert rules is None
    assert "Pick a cross-field rule kind" in error

    rules, error = builder_cross_parse._parse_cross_rules_form(
        form_of({"rule_kind": "sum_equals", "rule_left": "amount"}))
    assert rules is None
    assert "needs its expected total" in error

    rules, error = builder_cross_parse._parse_cross_rules_form(
        form_of({
            "rule_kind": "date_order", "rule_left": "start",
            "rule_right": "end", "rule_filter_column": "status",
            "rule_filter_values": "paid",
        }))
    assert rules is None
    assert "Only sum, balance, total band, and grouped" in error


def test_pickle_paths_resolve_to_leaf():
    leaf = builder_cross_parse._parse_cross_rules_form
    assert pickle.loads(pickle.dumps(leaf)) is leaf
    old_path = b"cbuilder_cross_forms\n_parse_cross_rules_form\n."
    assert pickle.loads(old_path) is leaf
