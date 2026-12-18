"""Track IG pins: contract sanitizing lives in checker_sanitize."""

import subprocess
import sys

import checker
import checker_sanitize

NAMES = [
    "TYPES", "TEMPLATE_PATTERNS", "_CROSS_RULE_KEYS", "_compact",
    "_limit", "cross_rule_keys", "sanitize_contract",
    "sanitize_cross_rules", "sanitize_expected_lists",
]


def test_identity_across_checker_and_leaf():
    for name in NAMES:
        assert getattr(checker, name) is getattr(
            checker_sanitize, name
        ), name
    assert checker.TYPES == (
        "string", "integer", "number", "boolean", "date", "email"
    )


def test_leaf_imports_without_checker():
    code = (
        "import sys; import checker_sanitize; "
        "assert 'checker' not in sys.modules; "
        "assert checker_sanitize.sanitize_contract('nope') is None; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert out.stdout.strip() == "ok"


def test_sanitize_contract_round_trip():
    out = checker.sanitize_contract({
        "name": "x",
        "columns": [
            {"name": "amount", "type": "number", "min": 0, "bogus": 1},
            {"name": "note", "type": "bogus"},
        ],
    })
    assert out["columns"][0]["min"] == 0.0
    assert "bogus" not in out["columns"][0]
    assert out["columns"][1]["type"] == "string"
    # A bad severity override refuses the whole contract rather
    # than silently downgrading a rule.
    assert checker.sanitize_contract({
        "name": "x",
        "columns": [{
            "name": "a", "type": "string",
            "severity_rules": {"bogus": "error"},
        }],
    }) is None
    compact = checker._compact({
        "name": "t",
        "columns": [{"name": "a", "min": 0, "required": False,
                     "max": None}],
        "cross_rules": [{"kind": "compare"}],
    })
    assert compact == {
        "name": "t",
        "columns": [{"name": "a", "min": 0}],
        "cross_rules": [{"kind": "compare"}],
    }


def test_cross_rules_and_expected_lists_round_trip():
    assert checker.cross_rule_keys("compare") == (
        "kind", "left", "op", "right", "tolerance", "severity"
    )
    assert checker.cross_rule_keys("nope") is None
    rules = checker.sanitize_cross_rules(
        [
            {"kind": "compare", "left": "a", "op": "lte",
             "right": "b", "bogus": 1},
            {"kind": "nope"},
            {"kind": "group_unique", "column": "a", "group_by": "b",
             "expected_list": "missing"},
        ],
        {"a", "b"},
        set(),
    )
    assert rules == [
        {"kind": "compare", "left": "a", "op": "lte", "right": "b"}
    ]
    assert checker.sanitize_expected_lists(
        {"good": ["x"], "bad ": ["y"], "n": "notalist"}
    ) == {"good": ["x"]}
