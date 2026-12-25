"""Track SO pins: contract form parsing lives in builder_contract_parse.

The parser body moved verbatim out of builder_forms; builder_forms
re-exports both names identically, and the parser still looks the
cross-rule and expected-list sub-parsers up on the builder_forms
module object at call time (the track KN seam).
"""

import pickle
import subprocess
import sys
from pathlib import Path

import builder_contract_parse
import builder_forms
import builder_new_routes
import builder_routes
import engine

REPO_ROOT = Path(__file__).resolve().parent.parent


class _Form:
    """Minimal stand-in for a submitted builder form."""

    def __init__(self, data=None):
        self._data = data or {}

    def getlist(self, key):
        return list(self._data.get(key, []))

    def get(self, key, default=None):
        values = self._data.get(key)
        if values:
            return values[0]
        return default


def _valid_form(**overrides):
    data = {
        "dataset_name": ["Orders in"],
        "col_name": ["amount"],
        "col_type": ["number"],
        "col_required": ["yes"],
        "col_unique": [""],
        "col_min": ["0"],
        "col_max": [""],
        "col_pattern": [""],
        "col_allowed": [""],
        "col_aliases": [""],
        "col_date_format": [""],
        "col_severity": [""],
    }
    data.update(overrides)
    return _Form(data)


def test_reexport_identity():
    assert builder_forms._parse_contract_form is (
        builder_contract_parse._parse_contract_form)
    assert builder_forms._to_limit is builder_contract_parse._to_limit
    assert builder_routes._parse_contract_form is (
        builder_contract_parse._parse_contract_form)
    assert builder_routes._to_limit is builder_contract_parse._to_limit
    assert builder_new_routes._parse_contract_form is (
        builder_contract_parse._parse_contract_form)


def test_module_home():
    assert builder_contract_parse._parse_contract_form.__module__ == (
        "builder_contract_parse")
    assert builder_contract_parse._to_limit.__module__ == (
        "builder_contract_parse")


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import builder_contract_parse\n"
        "assert 'builder_routes' not in sys.modules\n"
        "assert 'app' not in sys.modules\n"
        "assert builder_contract_parse._to_limit('2', 'integer') == (2.0, None)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT,
        capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(builder_contract_parse._parse_contract_form, protocol=2)
    assert pickle.loads(blob) is builder_contract_parse._parse_contract_form
    blob = pickle.dumps(builder_contract_parse._to_limit, protocol=2)
    assert pickle.loads(blob) is builder_contract_parse._to_limit


def test_old_path_pickle_resolves_through_reexport():
    func = builder_contract_parse._parse_contract_form
    original = func.__module__
    try:
        func.__module__ = "builder_forms"
        blob = pickle.dumps(func, protocol=2)
    finally:
        func.__module__ = original
    assert pickle.loads(blob) is builder_forms._parse_contract_form


def test_to_limit_round_trips():
    parse = builder_contract_parse._to_limit
    assert parse("", "number") == (None, None)
    assert parse("  ", "integer") == (None, None)
    assert parse("3.5", "number") == (3.5, None)
    assert parse("-2", "integer") == (-2.0, None)
    assert parse("2026-01-31", "date") == ("2026-01-31", None)
    value, error = parse("abc", "integer")
    assert value is None and "must be a number" in error
    value, error = parse("inf", "number")
    assert value is None and "finite" in error
    value, error = parse("x" * (engine.MAX_LIMIT + 1), "number")
    assert value is None and "characters" in error


def test_parse_contract_form_round_trip():
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert error is None
    assert contract == {
        "name": "Orders in",
        "columns": [{
            "name": "amount",
            "type": "number",
            "required": True,
            "unique": False,
            "min": 0.0,
            "max": None,
            "pattern": None,
            "allowed": None,
            "aliases": None,
        }],
    }


def test_parse_contract_form_via_reexport_matches():
    form = _valid_form()
    assert builder_forms._parse_contract_form(form) == (
        builder_contract_parse._parse_contract_form(form))


def test_parse_duplicate_column_rejected():
    form = _valid_form(
        col_name=["amount", "amount"], col_type=["number", "number"],
        col_required=["", ""], col_unique=["", ""], col_min=["", ""],
        col_max=["", ""], col_pattern=["", ""], col_allowed=["", ""],
        col_aliases=["", ""], col_date_format=["", ""], col_severity=["", ""])
    contract, error = builder_contract_parse._parse_contract_form(form)
    assert contract is None
    assert error == "Column 'amount' is listed twice."


def test_parse_bad_limit_names_the_column():
    contract, error = builder_contract_parse._parse_contract_form(
        _valid_form(col_min=["abc"]))
    assert contract is None
    assert error.startswith("amount: Min/max must be a number")


def test_parse_aliases_and_allowed():
    contract, error = builder_contract_parse._parse_contract_form(
        _valid_form(col_aliases=["Amt, amt "], col_allowed=["1, 2,2"]))
    assert error is None
    column = contract["columns"][0]
    assert column["aliases"] == ["Amt", "amt"]
    # Aliases are deduped by the parser; allowed values are not.
    assert column["allowed"] == ["1", "2", "2"]


def test_parse_severity_override_stored():
    kind = engine.SEVERITY_RULES[0]
    form = _valid_form(**{f"col_severity_{kind}": ["warning"]})
    contract, error = builder_contract_parse._parse_contract_form(form)
    assert error is None
    assert contract["columns"][0]["severity_rules"] == {kind: "warning"}


def test_subparsers_resolve_through_builder_forms(monkeypatch):
    sentinel_lists = {"regions": ["north"]}
    monkeypatch.setattr(
        builder_forms, "_parse_expected_lists_form",
        lambda form: (sentinel_lists, None))
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert error is None
    assert contract["expected_lists"] == sentinel_lists


def test_subparser_error_propagates_through_builder_forms(monkeypatch):
    monkeypatch.setattr(
        builder_forms, "_parse_cross_rules_form",
        lambda form: (None, "cross boom"))
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert contract is None
    assert error == "cross boom"


def test_leaf_attribute_does_not_rebind_subparser_seam(monkeypatch):
    # A same-named attribute on the leaf is not on the lookup path:
    # the parser reads the sub-parsers from builder_forms only.
    monkeypatch.setattr(
        builder_contract_parse, "_parse_expected_lists_form",
        lambda form: ({"bogus": []}, None), raising=False)
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert error is None
    assert "expected_lists" not in contract


def test_to_limit_patch_directions(monkeypatch):
    # _parse_contract_form looks _to_limit up on builder_forms at
    # call time, exactly as before the move, so patching
    # builder_forms governs the parse. Patching the leaf attribute
    # does not reach the parser, but still governs direct leaf
    # calls.
    monkeypatch.setattr(
        builder_forms, "_to_limit", lambda raw, col_type: (42.0, None))
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert error is None
    assert contract["columns"][0]["min"] == 42.0
    monkeypatch.undo()
    monkeypatch.setattr(
        builder_contract_parse, "_to_limit", lambda raw, col_type: (99.0, None))
    contract, error = builder_contract_parse._parse_contract_form(_valid_form())
    assert error is None
    assert contract["columns"][0]["min"] == 0.0
    assert builder_contract_parse._to_limit("5", "number") == (99.0, None)


def test_reverse_import_order_subprocess():
    code = (
        "import builder_forms\n"
        "import builder_contract_parse\n"
        "assert builder_forms._parse_contract_form is (\n"
        "    builder_contract_parse._parse_contract_form)\n"
        "assert builder_forms._to_limit is builder_contract_parse._to_limit\n"
        "assert builder_forms.engine is not None\n"
        "assert builder_forms.math is not None\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO_ROOT,
        capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
