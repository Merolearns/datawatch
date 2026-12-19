"""Track MK: redos error types and character sets extraction pins."""

import pickle
import subprocess
import sys

import pytest

import redos
import redos_errors
import redos_parser

MOVED = [
    "PatternTimeoutError",
    "PatternUnsafeError",
    "_DIGITS",
    "_SPACES",
    "_WORD",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(redos_errors, name) is getattr(redos_parser, name), name
        assert getattr(redos, name) is getattr(redos_errors, name), name


def test_charset_values():
    assert redos_errors._DIGITS == frozenset("0123456789")
    assert redos_errors._WORD == frozenset(
        "abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
    assert redos_errors._SPACES == frozenset(" \t\n\r\f\v")


def test_leaf_imports_without_redos_parser():
    code = (
        "import sys; import redos_errors; "
        "assert 'redos_parser' not in sys.modules; "
        "assert 'redos' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_error_round_trip():
    err = redos_errors.PatternUnsafeError("bad", column=3, pattern="x")
    assert str(err) == "bad"
    assert err.column == 3
    assert err.pattern == "x"
    assert issubclass(
        redos_errors.PatternTimeoutError, redos_errors.PatternUnsafeError)
    with pytest.raises(redos_errors.PatternUnsafeError):
        redos_parser._Parser("(?P<name").parse()
    with pytest.raises(redos_errors.PatternUnsafeError):
        redos.validate_pattern(r"(a+)+$")


def test_parser_uses_leaf_sets():
    branches = redos_parser._Parser(r"\d\w\s").parse()
    atoms = [atom for atom, _quant in branches[0]]
    assert atoms[0] == ("class", redos_errors._DIGITS)
    assert atoms[0][1] is redos_errors._DIGITS
    assert atoms[1][1] is redos_errors._WORD
    assert atoms[2][1] is redos_errors._SPACES


def test_pickle_by_leaf_path():
    blob = pickle.dumps(redos_errors.PatternUnsafeError)
    assert b"redos_errors" in blob
    assert pickle.loads(blob) is redos_errors.PatternUnsafeError
    old = b"credos_parser\nPatternUnsafeError\n."
    assert pickle.loads(old) is redos_errors.PatternUnsafeError
