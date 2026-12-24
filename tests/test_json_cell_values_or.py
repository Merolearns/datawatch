"""Track OR pins: flat JSON value conversion lives in json_cell_values.

The duplicate-key object hook, the constant hook, and cell text moved
verbatim from json_parsers into the leaf; json_parsers re-exports them
so the parsers and engine chain binds the identical objects.
"""

import pickle
import subprocess
import sys

import pytest

import engine
import json_cell_values
import json_parsers
import parsers

MOVED = ("_json_object", "_json_constant", "json_cell_text")


def test_moved_names_identical_across_chain():
    for name in MOVED:
        leaf = getattr(json_cell_values, name)
        assert getattr(json_parsers, name) is leaf
        assert getattr(parsers, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import json_cell_values\n"
        "assert 'json_parsers' not in sys.modules\n"
        "assert 'parsers' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    for name in MOVED:
        func = getattr(json_cell_values, name)
        assert pickle.loads(pickle.dumps(func)) is func
        old = ("cjson_parsers\n%s\n." % name).encode()
        assert pickle.loads(old) is func


def test_json_object_round_trip_and_duplicate_refusal():
    assert json_cell_values._json_object([("a", 1), ("b", 2)]) == {"a": 1, "b": 2}
    with pytest.raises(ValueError) as excinfo:
        json_cell_values._json_object([("a", 1), ("a", 2)])
    assert str(excinfo.value) == "Duplicate key 'a' in a JSON object."


def test_json_constant_refusal():
    with pytest.raises(ValueError) as excinfo:
        json_cell_values._json_constant("NaN")
    assert (
        str(excinfo.value)
        == "JSON value NaN is not allowed; use null for missing."
    )


def test_cell_text_scalar_round_trips():
    cell = json_cell_values.json_cell_text
    assert cell(None, 1, "c") == ""
    assert cell(True, 1, "c") == "true"
    assert cell(False, 1, "c") == "false"
    assert cell(42, 1, "c") == "42"
    assert cell(3.0, 1, "c") == "3"
    assert cell(3.25, 1, "c") == "3.25"
    assert cell("text", 1, "c") == "text"


def test_cell_text_refusals():
    cell = json_cell_values.json_cell_text
    with pytest.raises(ValueError, match="number too large"):
        cell(10**200, 1, "c")
    with pytest.raises(ValueError, match="non-finite number"):
        cell(float("inf"), 1, "c")
    with pytest.raises(ValueError, match="NUL character"):
        cell("a\x00b", 1, "c")
    with pytest.raises(ValueError, match="nested object"):
        cell({"a": 1}, 2, "col")
    with pytest.raises(ValueError, match="nested array"):
        cell([1], 2, "col")


def test_parse_round_trip_through_json_parsers():
    header, rows, kind = json_parsers.parse_json_bytes(
        b'[{"a": 1, "b": true, "c": null, "d": 2.5}, {"a": 2}]'
    )
    assert kind == "json"
    assert header == ["a", "b", "c", "d"]
    assert rows[0] == {"a": "1", "b": "true", "c": "", "d": "2.5"}
    assert rows[1] == {"a": "2", "b": "", "c": "", "d": ""}
    header, rows, kind = json_parsers.parse_json_bytes(b'{"a": 1}\n{"a": 2}\n')
    assert kind == "ndjson"
    assert [row["a"] for row in rows] == ["1", "2"]


def test_parse_refusals_keep_exact_messages():
    with pytest.raises(ValueError, match="Duplicate key 'a' in a JSON object."):
        json_parsers.parse_json_bytes(b'[{"a": 1, "a": 2}]')
    with pytest.raises(ValueError, match="use null for missing"):
        json_parsers.parse_json_bytes(b'[{"a": NaN}]')
    with pytest.raises(ValueError, match="holds a nested object"):
        json_parsers.parse_json_bytes(b'[{"a": {"b": 1}}]')


def test_patch_on_json_parsers_intercepts_parse(monkeypatch):
    seen = []

    def spy(value, row_no, column):
        seen.append((row_no, column))
        return "X"

    monkeypatch.setattr(json_parsers, "json_cell_text", spy)
    header, rows, kind = json_parsers.parse_json_bytes(b'[{"a": 1}]')
    assert seen == [(1, "a")]
    assert rows == [{"a": "X"}]


def test_patch_hooks_on_json_parsers_intercepts_parse(monkeypatch):
    calls = []

    def object_spy(pairs):
        calls.append("object")
        return dict(pairs)

    def constant_spy(name):
        calls.append(name)
        return None

    monkeypatch.setattr(json_parsers, "_json_object", object_spy)
    monkeypatch.setattr(json_parsers, "_json_constant", constant_spy)
    header, rows, kind = json_parsers.parse_json_bytes(b'[{"a": NaN}]')
    assert calls == ["NaN", "object"]
    assert rows == [{"a": ""}]
