"""Track OG pins: escape handling lives in redos_escapes.

The escape-resolution methods of the static pattern parser moved
from redos_parser into redos_escapes on a mixin that _Parser
inherits. These pins hold the identity chain (leaf, redos_parser,
redos, redos_errors), the leaf's import isolation, old-path pickle
resolution, and the exact parse results and rejection messages for
escaped patterns.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import redos
import redos_errors
import redos_escapes
import redos_parser

ROOT = Path(__file__).resolve().parent.parent

MOVED_METHODS = ("_parse_class_escape", "_escape_char", "_take_hex", "_parse_escape")


def test_parser_identity_chain():
    assert redos._Parser is redos_parser._Parser
    assert redos_parser._EscapeMixin is redos_escapes._EscapeMixin
    assert issubclass(redos_parser._Parser, redos_escapes._EscapeMixin)


def test_moved_methods_are_the_leaf_objects():
    for name in MOVED_METHODS:
        assert getattr(redos_parser._Parser, name) is getattr(
            redos_escapes._EscapeMixin, name
        ), name


def test_error_and_set_identity_across_modules():
    assert redos_escapes.PatternUnsafeError is redos_errors.PatternUnsafeError
    assert redos_parser.PatternUnsafeError is redos_errors.PatternUnsafeError
    assert redos.PatternUnsafeError is redos_errors.PatternUnsafeError
    assert redos_escapes._DIGITS is redos_errors._DIGITS is redos_parser._DIGITS
    assert redos_escapes._WORD is redos_errors._WORD is redos_parser._WORD
    assert redos_escapes._SPACES is redos_errors._SPACES is redos_parser._SPACES


def test_leaf_imports_without_parser_or_guard():
    code = (
        "import sys; import redos_escapes; "
        "assert 'redos_parser' not in sys.modules; "
        "assert 'redos' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_old_path_pickles_resolve_through_reexports():
    assert pickle.loads(b"credos_parser\n_Parser\n.") is redos_parser._Parser
    assert (
        pickle.loads(b"credos_parser\nPatternUnsafeError\n.")
        is redos_errors.PatternUnsafeError
    )
    assert pickle.loads(pickle.dumps(redos_parser._Parser)) is redos_parser._Parser


def test_escape_atoms_round_trip():
    branches = redos_parser._Parser(r"\d\w\s").parse()
    assert branches[0][0][0] == ("class", redos_errors._DIGITS)
    assert branches[0][1][0] == ("class", redos_errors._WORD)
    assert branches[0][2][0] == ("class", redos_errors._SPACES)
    branches = redos_parser._Parser(r"\x41\n\b\A").parse()
    assert branches[0][0][0] == ("char", "A")
    assert branches[0][1][0] == ("char", "\n")
    assert branches[0][2][0] == ("anchor",)
    assert branches[0][3][0] == ("anchor",)
    branches = redos_parser._Parser(r"\N{LATIN CAPITAL LETTER A}").parse()
    assert branches[0][0][0] == ("class", None)


def test_class_escape_round_trip():
    branches = redos_parser._Parser(r"[\d\s]").parse()
    kind, chars = branches[0][0][0]
    assert kind == "class"
    assert chars == redos_errors._DIGITS | redos_errors._SPACES
    branches = redos_parser._Parser(r"[\b]").parse()
    assert branches[0][0][0] == ("class", frozenset({"\b"}))
    branches = redos_parser._Parser(r"[\x41]").parse()
    assert branches[0][0][0] == ("class", frozenset({"A"}))
    branches = redos_parser._Parser(r"[A-C]").parse()
    assert branches[0][0][0] == ("class", frozenset({"A", "B", "C"}))


def test_escape_rejection_messages_unchanged():
    with pytest.raises(redos_parser.PatternUnsafeError) as exc:
        redos_parser._Parser("abc\\").parse()
    assert str(exc.value) == "trailing backslash"
    with pytest.raises(redos_parser.PatternUnsafeError) as exc:
        redos_parser._Parser(r"\xZZ").parse()
    assert str(exc.value) == "bad \\x escape"
    with pytest.raises(redos_parser.PatternUnsafeError) as exc:
        redos_parser._Parser(r"\u12").parse()
    assert str(exc.value) == "bad \\u escape"
    with pytest.raises(redos_parser.PatternUnsafeError) as exc:
        redos_parser._Parser(r"\N{UNCLOSED").parse()
    assert str(exc.value) == "bad \\N escape"


def test_guard_behavior_unchanged():
    assert redos.PATTERN_TIMEOUT_SECONDS == 2.0
    assert redos.MAX_PATTERN_LENGTH == 500
    assert redos.validate_pattern(r"^\d{3}-[A-Z]+$") is None
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern("(a+)+$")
