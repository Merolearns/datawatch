"""Track FU: cross-rule constants and core helpers in cross_core."""

import subprocess
import sys

import cross_core
import cross_rules
import engine

MOVED = [
    "COMPARE_OPS", "CROSS_RULE_KINDS", "FILTERABLE_KINDS",
    "GROUP_KINDS", "MAX_AGGREGATE_VALUE", "MAX_ALLOWED_VALUE",
    "MAX_CROSS_RULES", "MAX_EXPECTED_GROUPS", "MAX_EXPECTED_LISTS",
    "MAX_EXPECTED_LIST_NAME", "MAX_FILTER_VALUES", "MAX_TOLERANCE",
    "SEVERITIES", "_RuleViolations", "_semantic_cross_rule",
    "cross_rule_columns", "cross_rule_fingerprint",
    "expected_group_values", "materialize_expected_list",
]


def test_moved_names_identical():
    assert len(MOVED) == 19
    for name in MOVED:
        assert getattr(cross_rules, name) is getattr(cross_core, name)
    assert engine.MAX_CROSS_RULES is cross_core.MAX_CROSS_RULES
    assert cross_core.MAX_CROSS_RULES == 20
    assert "group_sum_equals" in cross_core.GROUP_KINDS


def test_leaf_imports_without_cross_rules():
    code = (
        "import sys; import cross_core; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_fingerprint_and_columns_round_trip():
    rule = {"kind": "compare", "left": "a", "right": "b", "op": "lte"}
    assert cross_rules.cross_rule_fingerprint(rule) == \
        cross_core.cross_rule_fingerprint(dict(rule))
    assert cross_rules.cross_rule_columns(rule) == ["a", "b"]
    # Severity is not part of rule identity.
    warned = dict(rule, severity="warning")
    assert cross_core.cross_rule_fingerprint(warned) == \
        cross_core.cross_rule_fingerprint(rule)


def test_expected_group_resolution_round_trip():
    contract = {"expected_lists": {"sites": ["North", "South"]}}
    rule = {"kind": "group_unique", "group_by": "site",
            "expected_list": "sites"}
    assert cross_rules.expected_group_values(contract, rule) == \
        ["North", "South"]
    resolved = cross_rules.materialize_expected_list(contract, rule)
    assert resolved["expected_groups"] == ["North", "South"]
    assert "expected_groups" not in rule
    assert cross_core.expected_group_values(contract,
                                            {"expected_list": "gone"}) == []
