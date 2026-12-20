"""Track NE: ack matcher finalize count-cap phase sectioned
into ack_matcher_count_cap."""

import pickle
import subprocess
import sys
from pathlib import Path

import ack_matcher
import ack_matcher_count_cap
import ack_matcher_finalize
from ack_matcher_count_cap import apply_aggregate_cap
from ack_matcher_finalize import FinalizeState, finalize_matcher

NAMES = ["apply_aggregate_cap"]


def test_identity_across_modules():
    assert len(NAMES) == 1
    for name in NAMES:
        assert getattr(ack_matcher_count_cap, name) is getattr(
            ack_matcher_finalize, name), name
        assert getattr(ack_matcher, name) is getattr(
            ack_matcher_count_cap, name), name


def test_leaf_imports_without_finalize_or_matcher():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_matcher_count_cap; "
        "assert 'ack_matcher_finalize' not in sys.modules; "
        "assert 'ack_matcher' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(apply_aggregate_cap)
    assert pickle.loads(blob) is apply_aggregate_cap


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cack_matcher_finalize\napply_aggregate_cap\n."
    assert pickle.loads(blob) is apply_aggregate_cap


def test_split_cap_still_resolves_through_finalize():
    # The count-cap phase was the only _split_cap user in
    # ack_matcher_finalize; the import stays as a re-export
    # so old-path references and pickles keep resolving to
    # the identical sections object.
    import ack_matcher_sections
    assert ack_matcher_finalize._split_cap is (
        ack_matcher_sections._split_cap)
    blob = b"cack_matcher_finalize\n_split_cap\n."
    assert pickle.loads(blob) is ack_matcher_sections._split_cap


def _state(ack_info, credited, excess, cap):
    return FinalizeState(
        None, ack_info, credited, excess, {}, cap, None)


def _entry(observed):
    return {
        "observed_count": observed, "excess_reasons": {},
        "guard_reasons": {}, "provisional": False,
        "column": "amount", "rule": "sum_equals",
    }


def test_leaf_demotion_round_trip():
    # Reserves alone exceed the cap, so quotas split the
    # cap across reviewed volume: {1: 2, 2: 1}.
    k1 = ("amount", "sum_equals", None, None, 1)
    k2 = ("amount", "sum_equals", None, None, 2)
    k3 = ("amount", "sum_equals", None, None, 3)
    k4 = ("region", "allowed", None, None, 4)
    k5 = ("region", "allowed", None, None, 5)
    state = _state(
        {1: _entry(3), 2: _entry(1)},
        {1: [k1, k2, k3], 2: [k4]},
        {2: [k5]},
        3,
    )
    calls = []
    demoted, promoted, counts = [], [], {}
    apply_aggregate_cap(
        state, lambda *a: calls.append(a),
        demoted, promoted, counts)
    assert demoted == [k3] and promoted == []
    assert counts == {}
    assert calls == [(1, "aggregate_cap", 1)]


def test_leaf_promotion_round_trip():
    # Reserves fit, growth splits the headroom: ack 1 grows
    # from one credited key to its quota of two.
    k1 = ("amount", "sum_equals", None, None, 1)
    k2 = ("amount", "sum_equals", None, None, 2)
    k3 = ("amount", "sum_equals", None, None, 3)
    k4 = ("region", "allowed", None, None, 4)
    state = _state(
        {1: _entry(1), 2: _entry(1)},
        {1: [k1], 2: [k4]},
        {1: [k2, k3]},
        3,
    )
    calls = []
    demoted, promoted, counts = [], [], {}
    apply_aggregate_cap(
        state, lambda *a: calls.append(a),
        demoted, promoted, counts)
    assert demoted == [] and promoted == [k2]
    assert counts == {1: 1}
    assert calls == [(1, "aggregate_cap", -1)]


def test_leaf_under_cap_is_noop():
    k1 = ("amount", "sum_equals", None, None, 1)
    state = _state({1: _entry(5)}, {1: [k1]}, {}, 10)
    calls = []
    demoted, promoted, counts = [], [], {}
    apply_aggregate_cap(
        state, lambda *a: calls.append(a),
        demoted, promoted, counts)
    assert demoted == [] and promoted == []
    assert counts == {} and calls == []


def test_leaf_exactly_at_cap_is_noop():
    k1 = ("amount", "sum_equals", None, None, 1)
    k2 = ("amount", "sum_equals", None, None, 2)
    state = _state({1: _entry(2)}, {1: [k1, k2]}, {}, 2)
    calls = []
    demoted, promoted, counts = [], [], {}
    apply_aggregate_cap(
        state, lambda *a: calls.append(a),
        demoted, promoted, counts)
    assert demoted == [] and promoted == []
    assert counts == {} and calls == []


def test_leaf_empty_candidates_is_noop():
    state = _state({}, {}, {}, 3)
    calls = []
    demoted, promoted, counts = [], [], {}
    apply_aggregate_cap(
        state, lambda *a: calls.append(a),
        demoted, promoted, counts)
    assert demoted == [] and promoted == []
    assert counts == {} and calls == []


def _fake_matches():
    def matches():
        pass
    matches._finalized = False
    matches.excess = 0
    matches.excess_by_ack = {}
    matches.aggregate_excess = 0
    matches.deviation_excess = 0
    matches.aggregate_deviation_excess = 0
    matches.provisional_excess = 0
    matches.acknowledged_total = 2
    matches.refill_credited = []
    return matches


def test_finalize_round_trip_through_leaf():
    matches = _fake_matches()
    # Streaming already tallied key2 as aggregate-cap
    # excess; the finalize pass reassigns the one credit
    # from ack 1 to ack 2 through the extracted phase.
    matches.excess = 1
    matches.aggregate_excess = 1
    matches.excess_by_ack = {2: 1}
    entry2 = dict(_entry(1), column="region", rule="allowed")
    entry2["excess_reasons"] = {"aggregate_cap": 1}
    entry2["guard_reasons"] = {"aggregate_cap": 1}
    key1 = ("channel", "allowed", None, None, 1)
    key2 = ("region", "allowed", None, None, 2)
    state = FinalizeState(
        matches,
        {1: dict(_entry(1), column="channel", rule="allowed"),
         2: entry2},
        {1: [key1]}, {2: [key2]}, {}, 1, None,
    )
    demoted, promoted = finalize_matcher(state)
    assert demoted == [key1] and promoted == [key2]
    assert matches.aggregate_excess == 1
    assert matches.excess == 1
    assert matches.excess_by_ack == {1: 1}
    # Idempotent: a second call moves nothing.
    assert finalize_matcher(state) == ([], [])
