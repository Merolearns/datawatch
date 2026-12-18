"""Track IV: redos static parser extraction pins."""

import subprocess
import sys

import pytest

import redos
import redos_parser

MOVED = [
    "PatternTimeoutError",
    "PatternUnsafeError",
    "_DIGITS",
    "_SPACES",
    "_WORD",
    "_Parser",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(redos, name) is getattr(redos_parser, name), name
    assert issubclass(redos.PatternTimeoutError, redos.PatternUnsafeError)
    assert redos._DIGITS == frozenset("0123456789")
    assert "_" in redos._WORD and " " in redos._SPACES


def test_leaf_imports_without_redos():
    code = (
        "import sys; import redos_parser; "
        "assert 'redos' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_parser_round_trip():
    branches = redos_parser._Parser(r"(\d{3})-([A-Z]+)").parse()
    assert len(branches) == 1
    assert [atom[0] for atom, _quant in branches[0]] == [
        "group", "char", "group"]
    assert [quant for _atom, quant in branches[0]] == [None, None, None]
    with pytest.raises(redos.PatternUnsafeError):
        redos_parser._Parser("(?P<name").parse()


def test_validate_and_match_round_trip():
    redos.validate_pattern(r"\d{3}-\w+")
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern(r"(a+)+$")
    compiled = redos.compile_pattern(r"\d+")
    assert redos.safe_fullmatch(compiled, "123") is True
    assert redos.safe_fullmatch(compiled, "12a") is False
