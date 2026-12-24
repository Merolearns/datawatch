"""Track NZ pins: group_unique evaluation lives in cross_group_unique.

The group_unique branch of the aggregate dispatcher moved
verbatim into the leaf; cross_aggregate re-exports the name so
existing callers are unchanged.
"""

import pickle
import subprocess
import sys

import cross_aggregate
import cross_group_unique
import cross_rules
import engine

COLUMNS = {
    "sku": {"type": "string"},
    "region": {"type": "string"},
    "channel": {"type": "string"},
}
HEADERS = {"sku": "SKU", "region": "Region", "channel": "Channel"}
RULE = {"kind": "group_unique", "column": "sku", "group_by": "region"}
ROWS = [
    {"SKU": "A1", "Region": "West", "Channel": "web"},
    {"SKU": "A1", "Region": "West", "Channel": "web"},
    {"SKU": "A1", "Region": "East", "Channel": "web"},
    {"SKU": "", "Region": "West", "Channel": "web"},
    {"SKU": "B2", "Region": "", "Channel": "web"},
]


def test_moved_name_identity():
    assert (
        cross_aggregate._evaluate_group_unique
        is cross_group_unique._evaluate_group_unique
    )
    # The dispatcher itself never moved; its identity chain is
    # the one existing callers already used.
    assert (
        cross_rules._evaluate_aggregate_rule
        is cross_aggregate._evaluate_aggregate_rule
    )
    assert (
        engine._evaluate_aggregate_rule
        is cross_aggregate._evaluate_aggregate_rule
    )


def test_leaf_isolation():
    code = (
        "import sys; import cross_group_unique; "
        "print('cross_aggregate' in sys.modules, "
        "'cross_rules' in sys.modules, 'engine' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "False False False"


def test_pickle_by_leaf_path():
    fn = cross_group_unique._evaluate_group_unique
    assert fn.__module__ == "cross_group_unique"
    assert pickle.loads(pickle.dumps(fn)) is fn


def test_group_unique_round_trip():
    arrived = [HEADERS["sku"], HEADERS["region"]]
    leaf_violations = []
    leaf_result = cross_group_unique._evaluate_group_unique(
        RULE, ROWS, COLUMNS, HEADERS, arrived, leaf_violations
    )
    dispatch_violations = []
    dispatch_result = cross_aggregate._evaluate_aggregate_rule(
        RULE, ROWS, COLUMNS, HEADERS, dispatch_violations
    )
    assert leaf_result == dispatch_result
    assert leaf_violations == dispatch_violations
    checks, skipped, filtered = dispatch_result
    assert (checks, skipped, filtered) == (3, 0, 0)
    assert len(dispatch_violations) == 1
    violation = dispatch_violations[0]
    assert violation["rule"] == "group_unique"
    assert violation["row"] == 2
    assert violation["column"] == "sku"
    assert violation["group"] == "West"
    assert violation["group_by"] == "region"
    assert "repeats within" in violation["message"]


def test_group_unique_zero_filter_round_trip():
    rule = dict(
        RULE, filter_column="channel", filter_values=["store"]
    )
    violations = []
    result = cross_aggregate._evaluate_aggregate_rule(
        rule, ROWS, COLUMNS, HEADERS, violations
    )
    assert result == (1, 0, 5)
    assert len(violations) == 1
    assert violations[0]["rule"] == "group_unique"
    assert "No rows matched the filter" in violations[0]["message"]


def test_group_unique_warning_severity_round_trip():
    violations = []
    cross_aggregate._evaluate_aggregate_rule(
        RULE, ROWS, COLUMNS, HEADERS, violations, severity="warning"
    )
    assert len(violations) == 1
    assert violations[0]["severity"] == "warning"
