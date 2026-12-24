"""Track RL pins: the CSV and delimited-text record parsing group
(csv_records, parse_csv_text, parse_delimited_text) lives in the
csv_parsing leaf; parsers re-exports it and engine re-exports it
onward, as the identical objects. Caps are still read dynamically
through the parser_caps module object.
"""

import hashlib
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import csv_parsing
import engine
import parser_caps
import parsers

MOVED = ("csv_records", "parse_csv_text", "parse_delimited_text")
ROOT = Path(__file__).resolve().parent.parent


def test_reexport_identity_chain():
    for name in MOVED:
        assert getattr(parsers, name) is getattr(csv_parsing, name)
        assert getattr(engine, name) is getattr(csv_parsing, name)


def test_module_home_is_leaf():
    for name in MOVED:
        assert getattr(csv_parsing, name).__module__ == "csv_parsing"


def test_leaf_collaborators_are_canonical_objects():
    import decimal_commas
    import text_intake

    assert csv_parsing.sniff_delimiter is text_intake.sniff_delimiter
    assert csv_parsing.DELIMITERS is text_intake.DELIMITERS
    assert csv_parsing.decimal_comma_columns is decimal_commas.decimal_comma_columns
    assert csv_parsing.normalize_decimal_commas is decimal_commas.normalize_decimal_commas
    assert csv_parsing.parser_caps is parser_caps


def test_leaf_isolation_subprocess():
    code = (
        "import csv_parsing, sys; "
        "print('parsers' in sys.modules, 'engine' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False False"


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(csv_parsing, name)
        assert pickle.loads(pickle.dumps(fn)) is fn


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        blob = b"\x80\x02cparsers\n" + name.encode() + b"\n."
        assert pickle.loads(blob) is getattr(csv_parsing, name)


def test_csv_records_round_trip_and_bom():
    records = list(csv_parsing.csv_records("\ufeffa,b\n1,2\n3,4\n"))
    assert records == [["a", "b"], ["1", "2"], ["3", "4"]]


def test_csv_records_header_guards():
    with pytest.raises(ValueError, match="duplicate column names"):
        list(csv_parsing.csv_records("a,a\n1,2\n"))
    with pytest.raises(ValueError, match="direction-control"):
        list(csv_parsing.csv_records("a\u202e,b\n1,2\n"))


def test_csv_records_caps_read_through_parser_caps(monkeypatch):
    monkeypatch.setattr(parser_caps, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="data rows"):
        list(csv_parsing.csv_records("a\n1\n2\n"))


def test_parse_csv_text_padding_and_extras():
    rows = csv_parsing.parse_csv_text("a,b,c\n1\n1,2,3,4\n")
    assert rows[0] == {"a": "1", "b": "", "c": ""}
    assert rows[1]["c"] == "3"
    assert rows[1][None] == ["4"]


def test_parse_delimited_semicolon_decimal_commas():
    header, rows, stored, info = csv_parsing.parse_delimited_text("a;b\n1,50;2\n")
    assert header == ["a", "b"]
    assert rows == [{"a": "1.50", "b": "2"}]
    assert stored == "a,b\n1.50,2\n"
    assert info == "semicolon-delimited, decimal commas normalized to decimal points"


def test_parse_delimited_tab_and_comma_storage():
    header, rows, stored, info = csv_parsing.parse_delimited_text("a\tb\n1\t2\n")
    assert (header, rows) == (["a", "b"], [{"a": "1", "b": "2"}])
    assert stored == "a,b\n1,2\n"
    assert info == "tab-delimited"
    original = "a,b\n1,2\n"
    _h, _r, stored, info = csv_parsing.parse_delimited_text(original)
    assert stored is original
    assert info == "comma-delimited"


def test_leaf_patch_governs_leaf_callers(monkeypatch):
    def stub(text, delimiter=","):
        yield ["x"]
        yield ["y"]

    monkeypatch.setattr(csv_parsing, "csv_records", stub)
    assert parsers.parse_csv_text("ignored") == [{"x": "y"}]
    header, rows, _stored, _info = parsers.parse_delimited_text("ignored")
    assert (header, rows) == (["x"], [{"x": "y"}])


def test_parsers_patch_does_not_reach_leaf_callers(monkeypatch):
    def stub(text, delimiter=","):
        yield ["x"]

    monkeypatch.setattr(parsers, "csv_records", stub)
    assert parsers.parse_csv_text("a\n1\n") == [{"a": "1"}]


def test_parsers_patch_governs_resident_content_hash(monkeypatch):
    def stub(text, delimiter=","):
        yield ["x"]
        yield ["y"]

    monkeypatch.setattr(parsers, "csv_records", stub)
    expected = hashlib.sha256("x\ny\n".encode("utf-8")).hexdigest()
    assert parsers.content_hash("anything") == expected
