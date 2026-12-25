"""Track RU pins: the aggregate deviation-cap phase of the
finalize pass lives in ack_matcher_deviation_cap, re-exported
identically by ack_matcher_finalize, with the FinalizeState
tally-attribute protocol and behavior unchanged."""

import pickle
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import ack_matcher
import ack_matcher_deviation_cap as leaf
import ack_matcher_finalize

REPO_ROOT = Path(__file__).resolve().parent.parent


def _matches(**overrides):
    matches = SimpleNamespace(
        _finalized=False,
        excess=0,
        aggregate_excess=0,
        aggregate_deviation_excess=0,
        provisional_excess=0,
        excess_by_ack={},
        acknowledged_total=0,
        refill_credited=[],
    )
    for key, value in overrides.items():
        setattr(matches, key, value)
    return matches


def _entry(**overrides):
    entry = {
        "excess_reasons": {},
        "guard_reasons": {},
        "observed_count": None,
        "column": "amount",
        "rule": "range",
    }
    entry.update(overrides)
    return entry


def _state(matches, ack_info, credited, excess_keys,
           deviations, cap, deviation_cap):
    return ack_matcher_finalize.FinalizeState(
        matches=matches,
        ack_info=ack_info,
        credited_keys=credited,
        aggregate_excess_keys=excess_keys,
        deviation_by_key=deviations,
        aggregate_cap=cap,
        aggregate_deviation_cap=deviation_cap,
    )


def _demotion_state():
    matches = _matches(acknowledged_total=2)
    ack_info = {1: _entry(), 2: _entry(column="qty")}
    state = _state(
        matches, ack_info,
        {1: ["k1"], 2: ["k2"]}, {},
        {"k1": [(1, Decimal("5"))],
         "k2": [(2, Decimal("3"))]},
        None, Decimal("4"),
    )
    return state, matches, ack_info


def test_reexport_identity():
    assert (
        ack_matcher_finalize.apply_aggregate_deviation_cap
        is leaf.apply_aggregate_deviation_cap
    )
    assert (
        ack_matcher.finalize_matcher
        is ack_matcher_finalize.finalize_matcher
    )
    assert (
        ack_matcher.FinalizeState
        is ack_matcher_finalize.FinalizeState
    )


def test_module_home():
    assert (
        leaf.apply_aggregate_deviation_cap.__module__
        == "ack_matcher_deviation_cap"
    )
    assert (
        ack_matcher_finalize.finalize_matcher.__module__
        == "ack_matcher_finalize"
    )
    assert (
        ack_matcher_finalize.FinalizeState.__module__
        == "ack_matcher_finalize"
    )


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import ack_matcher_deviation_cap; "
        "assert 'ack_matcher_finalize' not in sys.modules; "
        "assert 'ack_matcher' not in sys.modules; "
        "print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf.apply_aggregate_deviation_cap)
    assert (
        pickle.loads(blob)
        is leaf.apply_aggregate_deviation_cap
    )


def test_old_path_pickle_resolves_through_reexport():
    blob = (
        b"cack_matcher_finalize\n"
        b"apply_aggregate_deviation_cap\n."
    )
    assert (
        pickle.loads(blob)
        is leaf.apply_aggregate_deviation_cap
    )


def test_demotes_largest_deviation_first():
    state, matches, ack_info = _demotion_state()
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == ["k1"]
    assert promoted == []
    assert matches.aggregate_deviation_excess == 1
    assert matches.excess == 1
    assert matches.excess_by_ack == {1: 1}
    assert ack_info[1]["excess_reasons"] == {
        "aggregate_deviation_cap": 1
    }
    assert ack_info[1]["guard_reasons"] == {
        "aggregate_deviation_cap": 1
    }
    assert ack_info[2]["excess_reasons"] == {}
    assert ack_info[2]["guard_reasons"] == {}


def test_finalize_idempotent_second_call():
    state, matches, _ack_info = _demotion_state()
    first = ack_matcher_finalize.finalize_matcher(state)
    second = ack_matcher_finalize.finalize_matcher(state)
    assert first == (["k1"], [])
    assert second == ([], [])
    assert matches.aggregate_deviation_excess == 1


def test_under_cap_moves_nothing():
    matches = _matches(acknowledged_total=2)
    ack_info = {1: _entry(), 2: _entry(column="qty")}
    state = _state(
        matches, ack_info,
        {1: ["k1"], 2: ["k2"]}, {},
        {"k1": [(1, Decimal("2"))],
         "k2": [(2, Decimal("1"))]},
        None, Decimal("4"),
    )
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == []
    assert promoted == []
    assert matches.aggregate_deviation_excess == 0
    assert matches.excess == 0


def test_refill_promotes_freed_headroom():
    matches = _matches(
        acknowledged_total=2, excess=1, aggregate_excess=1,
        excess_by_ack={1: 1},
    )
    ack_info = {
        1: _entry(
            excess_reasons={"aggregate_cap": 1},
            guard_reasons={"aggregate_cap": 1},
        ),
        2: _entry(column="qty"),
    }
    state = _state(
        matches, ack_info,
        {1: ["k1"], 2: ["k2"]}, {1: ["k3"]},
        {"k1": [(1, Decimal("5"))],
         "k2": [(2, Decimal("1"))],
         "k3": [(1, Decimal("1"))]},
        2, Decimal("4"),
    )
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == ["k1"]
    assert promoted == ["k3"]
    assert matches.refill_credited == [1]
    assert matches.aggregate_deviation_excess == 1
    assert matches.aggregate_excess == 0
    assert matches.excess == 1
    assert matches.excess_by_ack == {1: 1}
    assert ack_info[1]["excess_reasons"] == {
        "aggregate_deviation_cap": 1
    }
    assert ack_info[1]["guard_reasons"] == {
        "aggregate_deviation_cap": 1
    }


def test_promoted_then_demoted_discloses_both_guards():
    matches = _matches(
        acknowledged_total=2, excess=2, aggregate_excess=2,
        excess_by_ack={1: 2},
    )
    ack_info = {
        1: _entry(
            observed_count=0,
            excess_reasons={"aggregate_cap": 2},
            guard_reasons={"aggregate_cap": 2},
        ),
        2: _entry(column="qty", observed_count=2),
    }
    state = _state(
        matches, ack_info,
        {2: ["b", "c"]}, {1: ["k1", "k1b"]},
        {"k1": [(1, Decimal("10"))],
         "k1b": [(1, Decimal("4"))],
         "b": [(2, Decimal("1"))],
         "c": [(2, Decimal("1"))]},
        3, Decimal("5"),
    )
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == []
    assert promoted == []
    assert matches.aggregate_deviation_excess == 1
    assert ack_info[1]["guard_reasons"] == {
        "aggregate_cap": 2,
        "aggregate_deviation_cap": 2,
    }
    assert ack_info[1]["excess_reasons"] == {
        "aggregate_cap": 1,
        "aggregate_deviation_cap": 1,
    }


def test_refill_skip_discloses_deviation_guard():
    matches = _matches(
        acknowledged_total=2, excess=1, aggregate_excess=1,
        excess_by_ack={1: 1},
    )
    ack_info = {
        1: _entry(
            excess_reasons={"aggregate_cap": 1},
            guard_reasons={"aggregate_cap": 1},
        ),
        2: _entry(column="qty"),
    }
    state = _state(
        matches, ack_info,
        {1: ["k1"], 2: ["k2"]}, {1: ["k3"]},
        {"k1": [(1, Decimal("5"))],
         "k2": [(2, Decimal("1"))],
         "k3": [(1, Decimal("4"))]},
        2, Decimal("4"),
    )
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == ["k1"]
    assert promoted == []
    assert matches.aggregate_excess == 1
    assert ack_info[1]["guard_reasons"] == {
        "aggregate_cap": 1,
        "aggregate_deviation_cap": 2,
    }
    assert ack_info[1]["excess_reasons"] == {
        "aggregate_cap": 1,
        "aggregate_deviation_cap": 1,
    }


def test_no_caps_early_return_and_finalized_short_circuit():
    matches = _matches()
    state = _state(matches, {}, {}, {}, {}, None, None)
    assert (
        ack_matcher_finalize.finalize_matcher(state)
        == ([], [])
    )
    assert matches._finalized is False
    done = _matches(_finalized=True)
    state = _state(
        done, {}, {}, {}, {}, 2, Decimal("4")
    )
    assert (
        ack_matcher_finalize.finalize_matcher(state)
        == ([], [])
    )
    assert done.excess == 0


def test_leaf_direct_call_round_trip():
    matches = _matches(acknowledged_total=2)
    ack_info = {1: _entry(), 2: _entry(column="qty")}
    state = _state(
        matches, ack_info,
        {1: ["k1"], 2: ["k2"]}, {},
        {"k1": [(1, Decimal("5"))],
         "k2": [(2, Decimal("3"))]},
        None, Decimal("4"),
    )
    calls = []

    def tally(ack_id, reason, delta):
        calls.append((ack_id, reason, delta))

    demoted, promoted = [], []
    leaf.apply_aggregate_deviation_cap(
        state, tally, demoted, promoted, {}
    )
    assert demoted == ["k1"]
    assert promoted == []
    assert calls == [(1, "aggregate_deviation_cap", 1)]


def test_patch_finalize_intercepts(monkeypatch):
    calls = []

    def recorder(state, tally, demoted, promoted,
                 promoted_counts):
        calls.append(state)
        demoted.append("sentinel")

    monkeypatch.setattr(
        ack_matcher_finalize,
        "apply_aggregate_deviation_cap",
        recorder,
    )
    state, _matches_obj, _ack_info = _demotion_state()
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert calls == [state]
    assert demoted == ["sentinel"]
    assert promoted == []


def test_patch_leaf_does_not_intercept(monkeypatch):
    def boom(*args):
        raise AssertionError("leaf patch reached finalize")

    monkeypatch.setattr(
        leaf, "apply_aggregate_deviation_cap", boom
    )
    state, matches, _ack_info = _demotion_state()
    demoted, promoted = (
        ack_matcher_finalize.finalize_matcher(state)
    )
    assert demoted == ["k1"]
    assert promoted == []
    assert matches.aggregate_deviation_excess == 1
