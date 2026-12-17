"""Track HB: JSON parsing and shared caps extracted from parsers."""

import subprocess
import sys

import pytest

import engine
import json_parsers
import parser_caps
import parsers

JSON_NAMES = [
    "JSON_CONTENT_TYPES",
    "JSON_PARSE_DEADLINE",
    "JSON_PRECHECK_MIN_BYTES",
    "JSON_SEGMENT_TRIGGER",
    "_JSON_TOKEN_RE",
    "_json_constant",
    "_json_exact_key_scan",
    "_json_key_precheck",
    "_json_object",
    "_json_text",
    "json_cell_text",
    "parse_json_bytes",
    "sniff_json_kind",
]

CAP_NAMES = [
    "MAX_CELL",
    "MAX_CELLS",
    "MAX_HEADER",
    "MAX_RAW_WIDTH",
    "MAX_ROWS",
    "MAX_SCANNED_ROWS",
    "MAX_TEXT",
]


def test_json_names_reexported_identically():
    for name in JSON_NAMES:
        assert getattr(parsers, name) is getattr(json_parsers, name), name
        assert getattr(engine, name) is getattr(json_parsers, name), name
    for name in CAP_NAMES:
        assert getattr(parsers, name) == getattr(parser_caps, name), name
        assert getattr(engine, name) == getattr(parser_caps, name), name
    assert parser_caps.MAX_ROWS == 20_000
    assert "application/json" in json_parsers.JSON_CONTENT_TYPES


def test_leaf_imports_without_parsers_or_engine():
    code = (
        "import sys; import json_parsers, parser_caps; "
        "assert 'parsers' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_json_and_ndjson_round_trip():
    header, rows, kind = parsers.parse_json_bytes(
        b'[{"a": "1", "b": 2}, {"a": "3"}]'
    )
    assert (header, kind) == (["a", "b"], "json")
    assert rows == [{"a": "1", "b": "2"}, {"a": "3", "b": ""}]
    header, rows, kind = engine.parse_json_bytes(b'{"a": "1"}\n{"a": "2"}\n')
    assert (header, kind) == (["a"], "ndjson")
    assert rows == [{"a": "1"}, {"a": "2"}]
    assert parsers.sniff_json_kind(b"a,b\n1,2\n") is None


def test_cap_patch_bites_through_parser_caps(monkeypatch):
    monkeypatch.setattr(parser_caps, "MAX_CELL", 3)
    with pytest.raises(ValueError, match="characters"):
        parsers.parse_json_bytes(b'[{"a": "1234"}]')
    with pytest.raises(ValueError, match="CSV cell"):
        parsers.parse_csv_text("a\n1234\n")
