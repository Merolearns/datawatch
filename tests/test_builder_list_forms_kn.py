"""Track KN pins: expected-list form helpers extracted to a leaf.

builder_forms re-exports every moved name identically (and
builder_routes and app re-export from there), so callers are
unchanged. The leaf never imports builder_forms. Patch
builder_list_forms for leaf-internal calls.
"""

import subprocess
import sys

from werkzeug.datastructures import MultiDict

import app as app_module
import builder_forms
import builder_list_forms
import builder_routes

MOVED = [
    "_builder_list_prefill",
    "_list_rows",
    "_parse_expected_lists_form",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(builder_forms, name) is getattr(
            builder_list_forms, name), name
        assert getattr(builder_routes, name) is getattr(
            builder_list_forms, name), name
        assert getattr(app_module, name) is getattr(
            builder_list_forms, name), name


def test_leaf_isolation():
    code = (
        "import sys; import builder_list_forms; "
        "assert 'builder_forms' not in sys.modules; "
        "assert 'builder_routes' not in sys.modules; "
        "assert 'app' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_parse_expected_lists_round_trip():
    form = MultiDict([
        ("list_name", "regions"),
        ("list_values", "north\nsouth\n"),
        ("list_name", ""),
        ("list_values", ""),
    ])
    lists, error = builder_list_forms._parse_expected_lists_form(form)
    assert error is None
    assert lists == {"regions": ["north", "south"]}
    # The resident path agrees.
    assert builder_forms._parse_expected_lists_form(form) == (
        lists, None)
    # Unfinished rows are errors, never dropped quietly.
    unnamed = MultiDict([("list_name", ""), ("list_values", "north")])
    lists, error = builder_list_forms._parse_expected_lists_form(
        unnamed)
    assert lists is None and "no name" in error
    empty = MultiDict([("list_name", "regions"), ("list_values", "")])
    lists, error = builder_list_forms._parse_expected_lists_form(empty)
    assert lists is None and "no groups" in error
    duplicate = MultiDict([
        ("list_name", "regions"), ("list_values", "north"),
        ("list_name", "regions"), ("list_values", "south"),
    ])
    lists, error = builder_list_forms._parse_expected_lists_form(
        duplicate)
    assert lists is None and "defined twice" in error


def test_list_rows_and_prefill_round_trip():
    rows = builder_list_forms._list_rows(
        {"regions": ["north", "south"]})
    assert rows == [{"name": "regions", "groups": "north\nsouth"}]
    # Already-built rows pass through unchanged.
    assert builder_list_forms._list_rows(rows) is rows
    assert builder_list_forms._list_rows(None) == []
    form = MultiDict([
        ("list_name", "regions"),
        ("list_values", "north\nsouth"),
    ])
    assert builder_list_forms._builder_list_prefill(form) == rows
    assert builder_forms._builder_list_prefill(form) == rows
