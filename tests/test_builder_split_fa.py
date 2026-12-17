"""Track FA pins: builder form helpers live in builder_forms.

The contract form parsing, expected-list and cross-rule form
parsing, and builder prefill row builders moved verbatim from
builder_routes.py into the leaf module builder_forms.py.
builder_routes re-exports every moved name identically (and
app.py re-exports from builder_routes for the trust route), so
callers are unchanged and the route map stays at 110 rules.
"""

from pathlib import Path

from werkzeug.datastructures import MultiDict

import app as app_module
import builder_forms
import builder_routes
from app import create_app

MOVED_NAMES = [
    "_col", "ORDERS_CONTRACT", "_to_limit",
    "_parse_contract_form", "_parse_expected_lists_form",
    "_list_rows", "_builder_list_prefill",
    "_parse_cross_rules_form", "_rule_rows",
    "_builder_rule_prefill", "CONTRACT_EXPORT_FORMAT",
    "CONTRACT_IMPORT_MAX_BYTES", "_CONTRACT_COLUMN_KEYS",
    "_keep_contract_key", "_builder_prefill",
]


def test_moved_names_reexported_identically():
    for name in MOVED_NAMES:
        assert getattr(builder_routes, name) is getattr(
            builder_forms, name), name
        assert getattr(app_module, name) is getattr(
            builder_forms, name), name


def test_builder_forms_is_a_leaf():
    source = Path(builder_forms.__file__).read_text(
        encoding="utf-8")
    assert "import builder_routes" not in source
    assert "import app" not in source
    assert "from app" not in source


def test_parse_contract_form_round_trip():
    form = MultiDict([
        ("dataset_name", "Orders"),
        ("col_name", "order_id"),
        ("col_type", "integer"),
        ("col_required", "yes"),
        ("col_unique", "yes"),
        ("col_min", "1"),
        ("col_max", ""),
        ("col_pattern", ""),
        ("col_allowed", ""),
        ("col_aliases", ""),
        ("col_date_format", ""),
        ("col_severity", ""),
    ])
    contract, error = builder_routes._parse_contract_form(form)
    assert error is None
    assert contract["name"] == "Orders"
    assert contract["columns"][0]["name"] == "order_id"
    assert contract["columns"][0]["required"] is True
    rows = builder_routes._builder_prefill(form)
    assert rows[0]["name"] == "order_id"


def test_route_map_still_110(tmp_path):
    app = create_app(db_path=str(tmp_path / "fa.db"))
    rules = {
        (rule.rule,
         tuple(sorted(rule.methods - {"HEAD", "OPTIONS"})),
         rule.endpoint)
        for rule in app.url_map.iter_rules()
    }
    assert len(rules) == 110
    assert not any(
        endpoint.startswith("builder_forms.")
        for _, _, endpoint in rules)
