"""Track KZ pins: group failure reporting lives in cross_group_failures."""

import subprocess
import sys

import cross_aggregate
import cross_group
import cross_group_failures
import cross_rules
import engine

NAMES = (
    "_report_group_failures",
    "_zero_filter_failure",
    "_expected_group_failures",
)


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(cross_group_failures, name)
        assert getattr(cross_group, name) is leaf
        assert getattr(cross_aggregate, name) is leaf
        assert getattr(cross_rules, name) is leaf
        assert getattr(engine, name) is leaf


def test_leaf_imports_without_resident():
    code = (
        "import sys; import cross_group_failures; "
        "assert 'cross_group' not in sys.modules; "
        "assert 'cross_aggregate' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_failure_reporting_round_trip():
    violations = []
    cross_group_failures._report_group_failures(
        [("Site North is short", "3", "amount", "North")],
        violations, "group_sum_equals", "error", group_by="site")
    assert len(violations) == 1
    assert violations[0]["group"] == "North"
    assert violations[0]["message"] == "Site North is short"
    violations = []
    rule = {"filter_column": "site", "filter_values": ["North"]}
    cross_group_failures._zero_filter_failure(
        rule, "balance", "amount", violations, "error")
    assert len(violations) == 1
    assert "could not run" in violations[0]["message"]


def test_expected_group_failures_round_trip():
    rule = {"kind": "group_count_band", "group_by": "site",
            "expected_groups": ["North", "East"]}
    failures, checks = cross_group_failures._expected_group_failures(
        rule, {"North"}, 0, 2)
    assert checks == 2
    assert len(failures) == 1
    assert "East" in failures[0][0]
    strict = dict(rule, strict_groups=True)
    failures, checks = cross_group_failures._expected_group_failures(
        strict, {"North", "East", "West"}, 0, 3)
    assert checks == 3
    assert len(failures) == 1
    assert "West" in failures[0][0]
    assert cross_group._expected_group_failures is (
        cross_group_failures._expected_group_failures)
