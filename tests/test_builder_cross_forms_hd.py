"""Track HD pins: cross-rule form helpers live in
builder_cross_forms.

Cross-rule form parsing and the rule row/prefill builders
moved verbatim from builder_forms.py into the leaf module
builder_cross_forms.py. builder_forms, builder_routes, and
app re-export every moved name identically, so callers are
unchanged and the route map stays at 110 rules.
"""

import subprocess
import sys

from werkzeug.datastructures import MultiDict

import app as app_module
import builder_cross_forms
import builder_forms
import builder_routes
from app import create_app

MOVED_NAMES = [
    "_parse_cross_rules_form", "_rule_rows",
    "_builder_rule_prefill",
]


def test_moved_names_reexported_identically():
    for name in MOVED_NAMES:
        leaf = getattr(builder_cross_forms, name)
        assert getattr(builder_forms, name) is leaf, name
        assert getattr(builder_routes, name) is leaf, name
        assert getattr(app_module, name) is leaf, name


def test_leaf_imports_without_builder_modules():
    code = (
        "import builder_cross_forms, sys; "
        "assert 'builder_forms' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_cross_rule_form_round_trip():
    form = MultiDict([
        ("rule_kind", "compare"),
        ("rule_left", "clicks"),
        ("rule_op", "lte"),
        ("rule_right", "impressions"),
    ])
    rules, error = builder_forms._parse_cross_rules_form(form)
    assert error is None
    assert rules[0]["kind"] == "compare"
    rows = builder_forms._rule_rows(rules)
    assert rows[0]["left"] == "clicks"
    prefill = builder_forms._builder_rule_prefill(form)
    assert prefill[0]["kind"] == "compare"


def test_route_map_still_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "hd.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert len(rules) == 110
    assert not any(
        endpoint.startswith("builder_cross_forms.")
        for _, _, endpoint in rules)
