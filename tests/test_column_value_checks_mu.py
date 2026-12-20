"""Track MU: single-column value checks extraction pins."""

import pickle
import subprocess
import sys

import column_value_checks
import engine

MOVED = ["_coerce_limit", "value_satisfies_column"]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(column_value_checks, name) is getattr(engine, name), name


def test_leaf_imports_without_engine():
    code = (
        "import sys; import column_value_checks; "
        "assert 'engine' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_coerce_limit_round_trip():
    coerce = column_value_checks._coerce_limit
    assert coerce(0.5, "integer") == 0.5
    assert coerce("3", "number") == 3.0
    assert coerce("2024-01-02", "date") == "2024-01-02"
    assert coerce("01/02/2024", "date", "mdy") == "2024-01-02"
    assert coerce("not a date", "date") == "not a date"
    assert coerce("abc", "string") == "abc"


def test_value_satisfies_round_trip():
    satisfies = column_value_checks.value_satisfies_column
    ranged = {"type": "integer", "min": 0, "max": 10}
    assert satisfies(ranged, "5") is True
    assert satisfies(ranged, "50") is False
    assert satisfies(ranged, "-1") is False
    assert satisfies(ranged, "five") is False
    decimal_min = {"type": "number", "min": 0.5}
    assert satisfies(decimal_min, "0.5") is True
    assert satisfies(decimal_min, "0.4") is False
    dated = {"type": "date", "min": "2024-01-01", "max": "2024-12-31"}
    assert satisfies(dated, "2024-06-15") is True
    assert satisfies(dated, "2025-06-15") is False
    patterned = {"type": "string", "pattern": "[a-z]+"}
    assert satisfies(patterned, "abc") is True
    assert satisfies(patterned, "ABC") is False
    assert satisfies({"type": "string", "pattern": "(a+)+$"}, "aaa") is False


def test_validate_still_uses_coerced_limits():
    contract = {
        "columns": [
            {"name": "qty", "type": "integer", "min": 1, "max": 3},
        ]
    }
    result = engine.validate([{"qty": "9"}], contract)
    rules = [v["rule"] for v in result["violations"]]
    assert "range" in rules
    ok = engine.validate([{"qty": "2"}], contract)
    assert ok["violations"] == []


def test_moved_globals_match_engine_bindings():
    for fn in (column_value_checks._coerce_limit,
               column_value_checks.value_satisfies_column):
        for name in ("parse_date", "type_is_valid", "_comparable",
                     "redos", "re"):
            assert fn.__globals__[name] is getattr(engine, name), name


def test_pickle_by_leaf_path():
    blob = pickle.dumps(column_value_checks.value_satisfies_column)
    assert b"column_value_checks" in blob
    assert pickle.loads(blob) is column_value_checks.value_satisfies_column
    old = b"cengine\nvalue_satisfies_column\n."
    assert pickle.loads(old) is column_value_checks.value_satisfies_column
