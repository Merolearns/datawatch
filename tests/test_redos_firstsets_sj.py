"""Track SJ pins: first-set analysis helpers live in redos_firstsets.

The five helpers moved verbatim from redos.py; redos re-exports them
under their original names and its resident _check_branches resolves
them through the redos module globals. These pins cover the identity
chain, the module home, leaf isolation, pickle paths, exact behavior
round trips, and the patch asymmetry in both directions.
"""

import pickle
import subprocess
import sys

import pytest

import redos
import redos_firstsets

MOVED = (
    "_atom_first",
    "_branch_first",
    "_group_has_quantifier",
    "_sets_overlap",
    "_ambiguous_alternation",
)


def test_reexport_identity():
    for name in MOVED:
        assert getattr(redos, name) is getattr(redos_firstsets, name), name


def test_module_home():
    for name in MOVED:
        assert getattr(redos_firstsets, name).__module__ == "redos_firstsets", name


def test_exception_identity():
    assert redos_firstsets.PatternUnsafeError is redos.PatternUnsafeError


def test_leaf_isolation_subprocess():
    code = (
        "import redos_firstsets, sys; "
        "assert 'redos' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "isolated"


def test_pickle_by_leaf_path():
    for name in MOVED:
        fn = getattr(redos_firstsets, name)
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn, name


def test_pickle_by_old_path():
    # A pickle naming the old redos path resolves through the re-export:
    # temporarily relabel the module attribute and use the standard API.
    fn = redos_firstsets._sets_overlap
    original = fn.__module__
    try:
        fn.__module__ = "redos"
        blob = pickle.dumps(fn, protocol=2)
    finally:
        fn.__module__ = original
    assert pickle.loads(blob) is fn


def _group_branches(pattern):
    branches = redos._Parser(pattern).parse()
    atom, _quant = branches[0][0]
    assert atom[0] == "group"
    return atom[1]


def test_sets_overlap_round_trip():
    overlap = redos_firstsets._sets_overlap
    assert overlap(frozenset("a"), frozenset("ab")) is True
    assert overlap(frozenset("a"), frozenset("b")) is False
    assert overlap(None, frozenset("b")) is True
    assert overlap(frozenset("a"), None) is True
    assert overlap(frozenset(), frozenset("a")) is False


def test_atom_and_branch_first_round_trip():
    branches = redos._Parser("a").parse()
    atom, _quant = branches[0][0]
    assert redos_firstsets._atom_first(atom) == (frozenset("a"), False)
    assert redos_firstsets._branch_first(branches[0]) == (frozenset("a"), False)
    star = redos._Parser("a*").parse()
    assert redos_firstsets._branch_first(star[0]) == (frozenset("a"), True)
    dot = redos._Parser(".").parse()
    dot_atom, _dot_quant = dot[0][0]
    assert redos_firstsets._atom_first(dot_atom) == (None, False)


def test_group_has_quantifier_round_trip():
    has = redos_firstsets._group_has_quantifier
    assert has(_group_branches("(a+)")) is True
    assert has(_group_branches("(ab)")) is False
    assert has(_group_branches("((a+))")) is True
    assert has(_group_branches("(a|b)")) is False


def test_ambiguous_alternation_round_trip():
    ambiguous = redos_firstsets._ambiguous_alternation
    assert ambiguous(_group_branches("(a|a)")) is True
    assert ambiguous(_group_branches("(a|b)")) is False
    assert ambiguous(_group_branches("(a)")) is False
    assert ambiguous(_group_branches("([0-9]|[5-9])")) is True


def test_guard_behavior_unchanged():
    # The static checker still rejects the catastrophic shapes and
    # accepts ordinary field validators, through the resident API.
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern("(a+)+$")
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern("(a|aa)+$")
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern("(a)\\1")
    redos.validate_pattern("abc[0-9]+")
    redos.validate_pattern("[A-Z]{2}[0-9]{4}")
    compiled = redos.compile_pattern("[0-9]+")
    assert redos.safe_fullmatch(compiled, "123") is True
    assert redos.safe_fullmatch(compiled, "12a") is False


def test_patch_on_redos_governs_checker(monkeypatch):
    # _check_branches resolves the helpers through redos module globals.
    monkeypatch.setattr(redos, "_ambiguous_alternation", lambda branches: False)
    redos.validate_pattern("(a|a)+")  # would raise without the patch


def test_patch_on_leaf_does_not_reach_checker(monkeypatch):
    monkeypatch.setattr(
        redos_firstsets, "_ambiguous_alternation", lambda branches: False
    )
    with pytest.raises(redos.PatternUnsafeError):
        redos.validate_pattern("(a|a)+")
