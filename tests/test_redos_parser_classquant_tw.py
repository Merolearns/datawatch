"""Track TW pins: the character-class and quantifier methods of
_Parser live in redos_parser_classquant on a mixin _Parser inherits.

Identity, module homes, leaf isolation, pickle by leaf path
(standard pickle API, protocol 2), and parse/guard round trips.
"""

import pickle
import subprocess
import sys

import redos
import redos_errors
import redos_escapes
import redos_parser
import redos_parser_classquant


def test_mixin_reexport_identity():
    assert redos_parser._ClassQuantMixin is redos_parser_classquant._ClassQuantMixin


def test_parser_inherits_both_mixins():
    assert issubclass(redos_parser._Parser, redos_parser_classquant._ClassQuantMixin)
    assert issubclass(redos_parser._Parser, redos_escapes._EscapeMixin)


def test_parser_identity_chain():
    assert redos._Parser is redos_parser._Parser


def test_moved_method_module_homes():
    assert redos_parser._Parser._parse_class.__module__ == "redos_parser_classquant"
    assert redos_parser._Parser._parse_quantifier.__module__ == "redos_parser_classquant"


def test_resident_method_module_homes():
    assert redos_parser._Parser.parse.__module__ == "redos_parser"
    assert redos_parser._Parser._parse_alt.__module__ == "redos_parser"
    assert redos_parser._Parser._parse_group.__module__ == "redos_parser"
    assert redos_parser._Parser._parse_escape.__module__ == "redos_escapes"


def test_parser_resolves_mixin_function_objects():
    assert (
        redos_parser._Parser._parse_class
        is redos_parser_classquant._ClassQuantMixin._parse_class
    )
    assert (
        redos_parser._Parser._parse_quantifier
        is redos_parser_classquant._ClassQuantMixin._parse_quantifier
    )


def test_leaf_error_type_identity():
    assert (
        redos_parser_classquant.PatternUnsafeError
        is redos_errors.PatternUnsafeError
        is redos_parser.PatternUnsafeError
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import redos_parser_classquant; "
        "assert 'redos_parser' not in sys.modules; "
        "assert 'redos' not in sys.modules; "
        "assert 'redos_errors' in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_mixin_by_leaf_path():
    blob = pickle.dumps(redos_parser_classquant._ClassQuantMixin, protocol=2)
    assert pickle.loads(blob) is redos_parser_classquant._ClassQuantMixin


def test_pickle_moved_methods_by_leaf_path():
    for name in ("_parse_class", "_parse_quantifier"):
        fn = getattr(redos_parser_classquant._ClassQuantMixin, name)
        blob = pickle.dumps(fn, protocol=2)
        assert pickle.loads(blob) is fn


def test_pickle_parser_by_resident_path():
    blob = pickle.dumps(redos_parser._Parser, protocol=2)
    assert pickle.loads(blob) is redos_parser._Parser


def test_class_parse_round_trips():
    cases = {
        "[abc]": [(("class", frozenset("abc")), None)],
        "[^abc]": [(("class", None), None)],
        "[]a]": [(("class", frozenset("]a")), None)],
        "[a-cx]": [(("class", frozenset("abcx")), None)],
        "[z-a]": [(("class", frozenset("za-")), None)],
        r"[\d]": [(("class", frozenset("0123456789")), None)],
        # An ANY class escape ends the class at once (pre-existing
        # behavior): the closing bracket is left to parse as a
        # literal character atom.
        r"[\D]": [(("class", None), None), (("char", "]"), None)],
    }
    for pattern, expected_branch in cases.items():
        assert redos_parser._Parser(pattern).parse() == [expected_branch], pattern


def test_quantifier_parse_round_trips():
    cases = {
        "a": None,
        "a*": (0, None),
        "a+": (1, None),
        "a?": (0, 1),
        "a{3}": (3, 3),
        "a{2,}": (2, None),
        "a{2,5}": (2, 5),
        "a*?": (0, None),
        "a++": (1, None),
    }
    for pattern, expected_quant in cases.items():
        branches = redos_parser._Parser(pattern).parse()
        assert branches[0][0][1] == expected_quant, pattern


def test_literal_brace_is_not_a_quantifier():
    for pattern in ("a{", "a{,5}", "a{2"):
        branches = redos_parser._Parser(pattern).parse()
        assert branches[0][0][1] is None, pattern


def test_unterminated_class_refused():
    try:
        redos_parser._Parser("[a-z").parse()
    except redos_errors.PatternUnsafeError as exc:
        assert "unterminated character class" in str(exc)
    else:
        raise AssertionError("expected PatternUnsafeError")


def test_guard_outcomes_unchanged():
    for pattern in ("^[a-z]+$", "[0-9]{2,4}", "(a|b)*c", "x{3}"):
        redos.validate_pattern(pattern)
    for pattern in ("(a+)+$", "([a-z]+)*$", "(a|aa)+$", r"\1"):
        try:
            redos.validate_pattern(pattern)
        except redos_errors.PatternUnsafeError:
            pass
        else:
            raise AssertionError(f"expected refusal: {pattern}")


def test_safe_fullmatch_round_trip():
    compiled = redos.compile_pattern("[a-c]{2,3}")
    assert redos.safe_fullmatch(compiled, "ab") is True
    assert redos.safe_fullmatch(compiled, "abcd") is False
    assert redos.safe_fullmatch(compiled, "az") is False


def test_leaf_class_patch_governs_parser(monkeypatch):
    sentinel = ("class", frozenset("!"))

    def fake_parse_class(self):
        # Consume the class text like the real method does.
        self.i = self.s.find("]", self.i) + 1
        return sentinel

    monkeypatch.setattr(
        redos_parser_classquant._ClassQuantMixin,
        "_parse_class",
        fake_parse_class,
    )
    branches = redos_parser._Parser("[abc]").parse()
    assert branches[0][0][0] == sentinel
