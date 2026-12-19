"""Track MH pins: text intake lives in text_intake."""

import pickle
import subprocess
import sys

import pytest

import engine
import parsers
import text_intake

NAMES = (
    "DELIMITERS",
    "decode_text_bytes",
    "sniff_delimiter",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(text_intake, name)
        assert getattr(parsers, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_resident():
    code = (
        "import sys; import text_intake; "
        "assert 'parsers' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_decode_text_bytes_round_trip():
    text, label = text_intake.decode_text_bytes("a,b\n1,2\n".encode("utf-8"))
    assert (text, label) == ("a,b\n1,2\n", "UTF-8")
    text, label = text_intake.decode_text_bytes(
        "a;b\n1;2\n".encode("utf-16")
    )
    assert label == "UTF-16"
    assert text.endswith("1;2\n")
    text, label = text_intake.decode_text_bytes("caf\xe9,x\n".encode("cp1252"))
    assert label == "Windows-1252 (assumed)"
    assert text.startswith("caf\u00e9")
    with pytest.raises(ValueError):
        text_intake.decode_text_bytes(b"a,b\x00\n1,2\n")


def test_sniff_delimiter_round_trip():
    assert text_intake.sniff_delimiter("a,b\n1,2\n") == ","
    assert text_intake.sniff_delimiter("a;b\n1;2\n") == ";"
    assert text_intake.sniff_delimiter("a\tb\n1\t2\n") == "\t"
    assert text_intake.sniff_delimiter("a|b\n1|2\n") == "|"
    assert text_intake.sniff_delimiter("") == ","
    assert text_intake.sniff_delimiter("only\nsingle\n") == ","


def test_decode_refuses_control_characters():
    with pytest.raises(ValueError):
        text_intake.decode_text_bytes(b"a,b\x0b\n1,2\n")


def test_sniff_ties_and_quotes():
    # Comma and semicolon both fit; comma wins the tie.
    assert text_intake.sniff_delimiter("a,b;c\n1,2;3\n") == ","
    # Delimiters inside quoted fields do not count.
    assert text_intake.sniff_delimiter('"a;b",c\n"1;2",3\n') == ","
    assert text_intake.sniff_delimiter('a;b\n"1,5";2\n') == ";"


def test_parse_delimited_text_uses_leaf():
    header, rows, stored, info = parsers.parse_delimited_text("a;b\n1;2\n")
    assert header == ["a", "b"]
    assert rows == [{"a": "1", "b": "2"}]
    assert info == "semicolon-delimited"
    assert stored == "a,b\n1,2\n"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(text_intake.decode_text_bytes)
    assert pickle.loads(blob) is text_intake.decode_text_bytes
