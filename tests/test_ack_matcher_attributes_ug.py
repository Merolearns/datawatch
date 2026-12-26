"""Track UG pins: the matcher attribute initialization tail
of warning_acknowledgement_matcher lives in
ack_matcher_attributes as _init_matcher_attributes.

The factory resolves it through the ack_matcher module
object at call time, so patching
ack_matcher._init_matcher_attributes intercepts
initialization for factory matchers and patching the leaf
name does not. The decimal text helper is passed from the
factory call site, so the factory code tree's global set
is unchanged by the move.
"""

import dis
import pickle
import subprocess
import sys
import types
from decimal import Decimal
from pathlib import Path

import ack_core
import ack_matcher
import ack_matcher_attributes as leaf
import ack_matcher_factory

ROOT = Path(__file__).resolve().parent.parent


def _ack(**kw):
    base = {
        "id": 1, "column_name": "amount", "rule": "not_null",
        "value": None, "group_value": None,
        "rule_fingerprint": None, "ceiling": 2,
        "observed_count": 1, "deviation_bound": "5",
        "observed_deviation": "1",
        "deviation_bounds_by_group": None,
        "materiality_percent": None,
    }
    base.update(kw)
    return base


def _global_names(code):
    names = set()
    for instruction in dis.get_instructions(code):
        if instruction.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            names.add(instruction.argval)
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            names |= _global_names(const)
    return names


def test_leaf_binds_identically_on_ack_matcher():
    assert (
        ack_matcher._init_matcher_attributes
        is leaf._init_matcher_attributes
    )


def test_leaf_function_module_home():
    assert (
        leaf._init_matcher_attributes.__module__
        == "ack_matcher_attributes"
    )


def test_factory_global_set_unchanged():
    names = _global_names(
        ack_matcher_factory
        .warning_acknowledgement_matcher.__code__
    )
    assert names == {
        "Decimal", "FinalizeState", "_ack_entry",
        "_ack_matcher_module", "_decimal_or_none",
        "_decimal_text", "_deviation_fired", "abs", "list",
    }


def test_factory_resolves_through_ack_matcher_module(monkeypatch):
    seen = {}
    sentinel = object()

    def stub(matches, finalize, ack_info, aggregate_cap,
             aggregate_deviation_cap, _decimal_text):
        seen.update(
            matches=matches, finalize=finalize,
            ack_info=ack_info, aggregate_cap=aggregate_cap,
            aggregate_deviation_cap=aggregate_deviation_cap,
            decimal_text=_decimal_text,
        )
        return sentinel

    monkeypatch.setattr(
        ack_matcher, "_init_matcher_attributes", stub
    )
    result = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=9)], aggregate_cap=4,
        aggregate_deviation_cap=Decimal("3"),
    )
    assert result is sentinel
    assert callable(seen["matches"])
    assert callable(seen["finalize"])
    assert sorted(seen["ack_info"]) == [9]
    assert seen["aggregate_cap"] == 4
    assert seen["aggregate_deviation_cap"] == Decimal("3")
    assert seen["decimal_text"] is ack_core._decimal_text


def test_leaf_patch_does_not_reach_factory(monkeypatch):
    def boom(*args):
        raise AssertionError("leaf patch reached the factory")

    # ack_matcher bound the original function object at
    # import time, so replacing the leaf module's attribute
    # cannot reach the factory through it.
    monkeypatch.setattr(leaf, "_init_matcher_attributes", boom)
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack()]
    )
    assert matcher.acknowledged_total == 0
    assert matcher.excess == 0


def test_leaf_isolation_subprocess():
    script = (
        "import sys\n"
        "import ack_matcher_attributes\n"
        "assert 'ack_matcher' not in sys.modules\n"
        "assert 'ack_matcher_factory' not in sys.modules\n"
        "assert 'ack_core' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_round_trip_leaf_path():
    blob = pickle.dumps(leaf._init_matcher_attributes, protocol=2)
    assert pickle.loads(blob) is leaf._init_matcher_attributes


def test_direct_leaf_call_sets_exact_state():
    def bare(column, rule, value):
        return False

    def finalize():
        return "done"

    info = {3: {"id": 3}}
    result = leaf._init_matcher_attributes(
        bare, finalize, info, 5, Decimal("2.50"),
        ack_core._decimal_text,
    )
    assert result is bare
    assert bare.finalize is finalize
    assert bare.refill_credited == []
    assert bare._finalized is False
    assert bare.excess == 0
    assert bare.excess_by_ack == {}
    assert bare.aggregate_excess == 0
    assert bare.deviation_excess == 0
    assert bare.aggregate_deviation_excess == 0
    assert bare.provisional_excess == 0
    assert bare.aggregate_cap == 5
    assert bare.aggregate_deviation_cap == "2.5"
    assert bare.acknowledged_total == 0
    assert bare.ack_info is info


def test_direct_leaf_call_none_deviation_cap():
    def bare(column, rule, value):
        return False

    leaf._init_matcher_attributes(
        bare, lambda: None, {}, None, None,
        ack_core._decimal_text,
    )
    assert bare.aggregate_cap is None
    assert bare.aggregate_deviation_cap is None


def test_direct_leaf_call_fresh_containers():
    def bare_one(column, rule, value):
        return False

    def bare_two(column, rule, value):
        return False

    for bare in (bare_one, bare_two):
        leaf._init_matcher_attributes(
            bare, lambda: None, {}, None, None,
            ack_core._decimal_text,
        )
    assert bare_one.refill_credited is not bare_two.refill_credited
    assert bare_one.excess_by_ack is not bare_two.excess_by_ack


def test_factory_matcher_starting_state():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=7)], aggregate_cap=3,
        aggregate_deviation_cap=Decimal("2.50"),
    )
    assert matcher.refill_credited == []
    assert matcher._finalized is False
    assert matcher.excess == 0
    assert matcher.excess_by_ack == {}
    assert matcher.aggregate_excess == 0
    assert matcher.deviation_excess == 0
    assert matcher.aggregate_deviation_excess == 0
    assert matcher.provisional_excess == 0
    assert matcher.aggregate_cap == 3
    assert matcher.aggregate_deviation_cap == "2.5"
    assert matcher.acknowledged_total == 0
    assert sorted(matcher.ack_info) == [7]
    assert callable(matcher.finalize)


def test_factory_matcher_finalize_still_wired():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher([])
    assert matcher._finalized is False
    # The attached finalize wrapper runs the real finalize
    # pass through the ack_matcher module object; an empty
    # matcher finalizes to two empty lists.
    assert matcher.finalize() == ([], [])
