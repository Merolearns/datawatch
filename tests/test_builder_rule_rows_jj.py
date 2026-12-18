"""Track JJ pins: cross-rule row builders live in
builder_rule_rows.

The rule row normalizer and the rejected-form prefill
builder moved verbatim from builder_cross_forms.py into
the leaf module builder_rule_rows.py. builder_cross_forms,
builder_forms, builder_routes, and app re-export every
moved name identically, so callers are unchanged.
"""

import subprocess
import sys

from werkzeug.datastructures import MultiDict

import app as app_module
import builder_cross_forms
import builder_forms
import builder_routes
import builder_rule_rows

MOVED_NAMES = ["_rule_rows", "_builder_rule_prefill"]


def test_moved_names_reexported_identically():
    for name in MOVED_NAMES:
        leaf = getattr(builder_rule_rows, name)
        assert getattr(builder_cross_forms, name) is leaf, name
        assert getattr(builder_forms, name) is leaf, name
        assert getattr(builder_routes, name) is leaf, name
        assert getattr(app_module, name) is leaf, name


def test_leaf_imports_without_builder_modules():
    code = (
        "import builder_rule_rows, sys; "
        "assert 'builder_cross_forms' not in sys.modules; "
        "assert 'builder_forms' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_rule_rows_round_trip():
    rows = builder_rule_rows._rule_rows([
        {"kind": "sum_equals", "column": "amount",
         "expected_column": "total", "severity": "warning"},
        {"kind": "group_sum_equals", "column": "amount",
         "group_by": "region", "expected": 10,
         "expected_groups": ["north", "south"],
         "strict_groups": True},
        "not a rule",
    ])
    assert len(rows) == 2
    assert rows[0]["kind"] == "sum_equals_column"
    assert rows[0]["left"] == "amount"
    assert rows[0]["right"] == "total"
    assert rows[0]["severity"] == "warning"
    assert rows[1]["expected"] == 10
    assert rows[1]["expected_groups"] == "north\nsouth"
    assert rows[1]["strict_groups"] == "yes"
    assert builder_rule_rows._rule_rows(None) == []


def test_builder_rule_prefill_round_trip():
    form = MultiDict([
        ("rule_kind", "compare"),
        ("rule_left", "clicks"),
        ("rule_op", "bogus"),
        ("rule_right", "impressions"),
        ("rule_severity", "warning"),
        ("rule_kind", "not_a_kind"),
        ("rule_left", "ignored"),
    ])
    rows = builder_rule_rows._builder_rule_prefill(form)
    assert len(rows) == 1
    assert rows[0]["kind"] == "compare"
    assert rows[0]["left"] == "clicks"
    assert rows[0]["op"] == "lte"
    assert rows[0]["right"] == "impressions"
    assert rows[0]["severity"] == "warning"
