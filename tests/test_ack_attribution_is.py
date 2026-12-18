"""Track IS: attribution helpers extracted to ack_attribution."""

import subprocess
import sys
from pathlib import Path

import ack_attribution
import ack_create
import acks
import store

NAMES = [
    "_cross_rule_attributed_columns",
    "_warning_group_is_acknowledgeable",
]


def test_identity_across_modules():
    assert len(NAMES) == 2
    for name in NAMES:
        assert getattr(ack_create, name) is getattr(
            ack_attribution, name), name
        assert getattr(acks, name) is getattr(
            ack_attribution, name), name
        assert getattr(store, name) is getattr(
            ack_attribution, name), name


def test_leaf_imports_without_ack_create():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_attribution; "
        "assert 'ack_create' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_attributed_columns_round_trip():
    f = ack_attribution._cross_rule_attributed_columns
    assert f({"kind": "date_order", "right": "shipped"}) == {"shipped"}
    assert f({"kind": "compare", "left": "a"}) == {"a"}
    assert f({"kind": "group_unique", "column": "v",
              "group_by": "g"}) == {"v", "g"}
    assert f({"kind": "sum_equals", "column": "amt",
              "expected_column": "total"}) == {"amt", "total"}
    assert f({"kind": "row_count_band"}) == {""}
    assert f({"kind": "unknown"}) == set()


def test_acknowledgeable_round_trip():
    contract = {
        "columns": [
            {"name": "channel", "type": "string",
             "severity_rules": {"allowed": "warning"}},
            {"name": "amount", "type": "number"},
        ],
        "cross_rules": [
            {"kind": "compare", "left": "start", "right": "end",
             "severity": "warning"},
        ],
    }
    f = ack_attribution._warning_group_is_acknowledgeable
    assert f(contract, "channel", "allowed") is True
    assert f(contract, "amount", "allowed") is False
    assert f(contract, "start", "compare") is True
    assert f(contract, "end", "compare") is False
    assert f(contract, "channel", "no_such_rule") is False
