"""Track OX pins: cross-rule sanitizing lives in checker_sanitize_cross."""

import pickle
import subprocess
import sys

import checker
import checker_sanitize
import checker_sanitize_cross as leaf

MOVED = (
    "_CROSS_RULE_KEYS",
    "cross_rule_keys",
    "sanitize_cross_rules",
    "sanitize_expected_lists",
)


def test_moved_names_identical_across_chain():
    for name in MOVED:
        assert getattr(leaf, name) is getattr(checker_sanitize, name)
        assert getattr(checker, name) is getattr(leaf, name)


def test_leaf_isolation():
    code = (
        "import sys; import checker_sanitize_cross; "
        "assert 'checker_sanitize' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print('isolated')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_leaf_and_old_paths():
    assert pickle.loads(pickle.dumps(leaf.cross_rule_keys)) is leaf.cross_rule_keys
    old = pickle.loads(b"cchecker_sanitize\ncross_rule_keys\n.")
    assert old is leaf.cross_rule_keys
    old = pickle.loads(b"cchecker\nsanitize_cross_rules\n.")
    assert old is leaf.sanitize_cross_rules


def test_cross_rule_keys_round_trip():
    assert leaf.cross_rule_keys("compare") == (
        "kind", "left", "op", "right", "tolerance", "severity",
    )
    assert leaf.cross_rule_keys("group_unique") is leaf._CROSS_RULE_KEYS["group_unique"]
    assert leaf.cross_rule_keys("nope") is None
    assert leaf.cross_rule_keys(None) is None


def test_sanitize_expected_lists_round_trip():
    raw = {"good": ["x", "y"], " padded ": ["a"], 5: ["a"], "strvals": "nope"}
    out = leaf.sanitize_expected_lists(raw)
    assert out == {"good": ["x", "y"]}
    assert out["good"] == raw["good"] and out["good"] is not raw["good"]
    assert leaf.sanitize_expected_lists("nope") == {}
    assert leaf.sanitize_expected_lists(None) == {}


def test_sanitize_cross_rules_round_trip():
    raw = [
        {"kind": "compare", "left": "a", "op": "lte", "right": "b", "junk": 1},
        {"kind": "nope", "left": "a"},
        {"kind": "compare", "left": "a", "op": "lte", "right": "zzz"},
        {"kind": "compare", "left": "a", "op": "lte", "right": "b",
         "severity": "error"},
        {"kind": "compare", "left": "a", "op": "lte", "right": "b",
         "severity": "warning"},
        "not-a-dict",
    ]
    out = leaf.sanitize_cross_rules(raw, {"a", "b"})
    assert out == [
        {"kind": "compare", "left": "a", "op": "lte", "right": "b"},
        {"kind": "compare", "left": "a", "op": "lte", "right": "b"},
        {"kind": "compare", "left": "a", "op": "lte", "right": "b",
         "severity": "warning"},
    ]
    assert leaf.sanitize_cross_rules("nope", {"a"}) == []


def test_sanitize_cross_rules_expected_list_gate():
    raw = [{"kind": "group_unique", "column": "a", "group_by": "b",
            "expected_list": "good"}]
    kept = leaf.sanitize_cross_rules(raw, {"a", "b"}, {"good"})
    assert kept == [
        {"kind": "group_unique", "column": "a", "group_by": "b",
         "expected_list": "good"}
    ]
    assert leaf.sanitize_cross_rules(raw, {"a", "b"}, set()) == []
    assert leaf.sanitize_cross_rules(raw, {"a", "b"}) == []


def test_sanitize_contract_round_trip_through_leaf():
    contract = {
        "name": "T",
        "columns": [
            {"name": "a", "type": "integer"},
            {"name": "b", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "group_unique", "column": "a", "group_by": "b",
             "expected_list": "good", "junk": 1}
        ],
        "expected_lists": {"good": ["x"]},
    }
    out = checker_sanitize.sanitize_contract(contract)
    assert out is not None
    assert out["cross_rules"] == [
        {"kind": "group_unique", "column": "a", "group_by": "b",
         "expected_list": "good"}
    ]
    assert out["expected_lists"] == {"good": ["x"]}


def test_patch_expected_lists_on_checker_sanitize_intercepts(monkeypatch):
    contract = {
        "name": "T",
        "columns": [{"name": "a", "type": "integer"}],
        "expected_lists": {"good": ["x"]},
    }
    monkeypatch.setattr(checker_sanitize, "sanitize_expected_lists",
                        lambda raw: {})
    # The patched sanitizer drops the list, so the contract is
    # refused whole rather than silently weakened.
    assert checker_sanitize.sanitize_contract(contract) is None


def test_patch_on_leaf_does_not_intercept_contract(monkeypatch):
    contract = {
        "name": "T",
        "columns": [
            {"name": "a", "type": "integer"},
            {"name": "b", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "group_unique", "column": "a", "group_by": "b",
             "expected_list": "good"}
        ],
        "expected_lists": {"good": ["x"]},
    }
    monkeypatch.setattr(leaf, "sanitize_cross_rules",
                        lambda r, c, l=None: [])
    out = checker_sanitize.sanitize_contract(contract)
    # Resident callers resolve through checker_sanitize globals,
    # so the rules survive a patch aimed only at the leaf.
    assert out is not None and "cross_rules" in out


def test_patch_on_checker_sanitize_intercepts_contract(monkeypatch):
    contract = {
        "name": "T",
        "columns": [
            {"name": "a", "type": "integer"},
            {"name": "b", "type": "integer"},
        ],
        "cross_rules": [
            {"kind": "group_unique", "column": "a", "group_by": "b",
             "expected_list": "good"}
        ],
        "expected_lists": {"good": ["x"]},
    }
    monkeypatch.setattr(checker_sanitize, "sanitize_cross_rules",
                        lambda r, c, l=None: [])
    out = checker_sanitize.sanitize_contract(contract)
    assert out is not None
    assert "cross_rules" not in out
