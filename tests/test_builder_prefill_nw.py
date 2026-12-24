"""Track NW pins: the builder prefill row builder lives in
builder_prefill.py and is re-exported identically through
builder_forms, builder_routes, builder_new_routes and app.
"""

import pickle

import app as app_module
import builder_forms
import builder_new_routes
import builder_prefill
import builder_routes
import engine


class _Form:
    """Minimal stand-in for a submitted builder form."""

    def __init__(self, data):
        self._data = data

    def getlist(self, key):
        return list(self._data.get(key, []))


def test_prefill_identity_chain():
    leaf = builder_prefill._builder_prefill
    assert builder_forms._builder_prefill is leaf
    assert builder_routes._builder_prefill is leaf
    assert builder_new_routes._builder_prefill is leaf
    assert app_module._builder_prefill is leaf


def test_prefill_leaf_isolation():
    globals_ = builder_prefill._builder_prefill.__globals__
    assert globals_["engine"] is engine
    assert "builder_forms" not in globals_
    assert "builder_routes" not in globals_
    assert builder_prefill._builder_prefill.__module__ == "builder_prefill"


def test_prefill_pickle_by_leaf_path():
    blob = pickle.dumps(builder_prefill._builder_prefill)
    assert b"builder_prefill" in blob
    assert pickle.loads(blob) is builder_prefill._builder_prefill


def test_prefill_old_path_pickle_resolves_through_reexport():
    # Pickles written when the function lived in builder_forms name
    # the old module path; the re-export resolves them to the leaf.
    legacy = b"cbuilder_forms\n_builder_prefill\n."
    assert pickle.loads(legacy) is builder_prefill._builder_prefill


def test_prefill_round_trip_full_row():
    data = {
        "col_name": ["order_id"],
        "col_type": ["integer"],
        "col_required": ["yes"],
        "col_unique": ["yes"],
        "col_min": ["0"],
        "col_max": ["10"],
        "col_pattern": ["^a"],
        "col_allowed": ["a, b"],
        "col_aliases": ["oid, order id"],
        "col_date_format": [""],
        "col_severity": ["warning"],
    }
    for kind in engine.SEVERITY_RULES:
        data[f"col_severity_{kind}"] = ["error"]
    rows = builder_prefill._builder_prefill(_Form(data))
    assert rows == [
        {
            "name": "order_id",
            "type": "integer",
            "required": True,
            "unique": True,
            "min": "0",
            "max": "10",
            "pattern": "^a",
            "allowed": ["a", "b"],
            "aliases": ["oid", "order id"],
            "date_format": None,
            "severity": "warning",
            "severity_rules": {kind: "error" for kind in engine.SEVERITY_RULES},
        }
    ]


def test_prefill_round_trip_bad_type_and_defaults():
    data = {
        "col_name": ["weird"],
        "col_type": ["bogus"],
    }
    rows = builder_forms._builder_prefill(_Form(data))
    assert rows == [
        {
            "name": "weird",
            "type": "string",
            "required": False,
            "unique": False,
            "min": "",
            "max": "",
            "pattern": "",
            "allowed": None,
            "aliases": None,
            "date_format": None,
            "severity": "error",
            "severity_rules": {},
        }
    ]


def test_prefill_empty_form_returns_blank_row():
    rows = builder_routes._builder_prefill(_Form({}))
    assert rows == [
        {
            "name": "",
            "type": "string",
            "required": False,
            "unique": False,
            "min": "",
            "max": "",
            "pattern": "",
            "allowed": None,
            "aliases": None,
            "date_format": None,
            "severity": "error",
            "severity_rules": {},
        }
    ]
