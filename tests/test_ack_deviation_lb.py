"""Track LB: deviation constants and helpers extracted to ack_deviation."""

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import ack_core
import ack_deviation
import acks
import store

NAMES = [
    "ACK_DEVIATION_MULTIPLIER", "ACK_DEVIATION_FLOOR",
    "NUMERIC_AGGREGATE_RULES", "_decimal_or_none", "_decimal_text",
    "ack_deviation_bound_for", "_parse_deviation_bounds_by_group",
    "_deviation_bounds_by_group_text",
    "ack_aggregate_deviation_cap_for",
]


def test_identity_across_modules():
    assert len(NAMES) == 9
    for name in NAMES:
        assert getattr(ack_deviation, name) is getattr(ack_core, name), name
        assert getattr(acks, name) is getattr(ack_deviation, name), name
        assert getattr(store, name) is getattr(ack_deviation, name), name
    assert ack_deviation.ACK_DEVIATION_MULTIPLIER == 2
    assert ack_deviation.ACK_DEVIATION_FLOOR == Decimal("1")
    assert ack_deviation.NUMERIC_AGGREGATE_RULES == frozenset((
        "sum_equals", "balance", "total_band", "group_sum_equals"))


def test_leaf_imports_without_ack_core():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_deviation; "
        "assert 'ack_core' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_decimal_and_bound_round_trip():
    leaf = ack_deviation
    assert leaf._decimal_or_none("2.5") == Decimal("2.5")
    assert leaf._decimal_or_none("junk") is None
    assert leaf._decimal_or_none(None) is None
    assert leaf._decimal_or_none("NaN") is None
    assert leaf._decimal_text(Decimal("2.500")) == "2.5"
    assert leaf._decimal_text(Decimal("0")) == "0"
    assert leaf.ack_deviation_bound_for(Decimal("3")) == Decimal("6")
    assert leaf.ack_deviation_bound_for(Decimal("0.5")) == Decimal("1.5")
    bounds = {"group-a": (Decimal("2"), Decimal("4"))}
    text = leaf._deviation_bounds_by_group_text(bounds)
    assert leaf._parse_deviation_bounds_by_group(text) == bounds
    assert leaf._parse_deviation_bounds_by_group("") == {}
    assert leaf._parse_deviation_bounds_by_group("not json") == {}
    assert leaf._parse_deviation_bounds_by_group('{"g": 5}') == {}


def test_aggregate_deviation_cap_round_trip():
    cap = ack_deviation.ack_aggregate_deviation_cap_for
    one = [{"rule": "sum_equals", "deviation_bound": "10"}]
    assert cap(None, one) == Decimal("10")
    assert cap("7", one) == Decimal("7")
    two = one + [{"rule": "balance", "deviation_bound": "10"}]
    assert cap(None, two) == Decimal("16")
    assert cap(None, []) is None
    assert cap(None, [{"rule": "required",
                       "deviation_bound": "10"}]) is None
    legacy = [{"rule": "sum_equals", "deviation_bound": None}]
    assert cap(None, legacy) is None
    material = [{"rule": "sum_equals", "deviation_bound": "10",
                 "materiality_percent": "5"}]
    assert cap(None, material) is None
    grouped = [{
        "rule": "group_sum_equals",
        "deviation_bound": "99",
        "deviation_bounds_by_group":
            ack_deviation._deviation_bounds_by_group_text(
                {"g1": (Decimal("1"), Decimal("3")),
                 "g2": (Decimal("2"), Decimal("4"))}),
    }]
    assert cap(None, grouped) == Decimal("7")
