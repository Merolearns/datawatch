"""Track MP: ack matcher finalize pass sectioned into
ack_matcher_finalize (state-object sectioning)."""

import pickle
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import ack_matcher
import ack_matcher_finalize
from ack_matcher_finalize import FinalizeState, finalize_matcher

NAMES = ["FinalizeState", "finalize_matcher"]


def test_identity_across_modules():
    assert len(NAMES) == 2
    for name in NAMES:
        assert getattr(ack_matcher, name) is getattr(
            ack_matcher_finalize, name), name


def test_leaf_imports_without_ack_matcher():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import sys; import ack_matcher_finalize; "
        "assert 'ack_matcher' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], cwd=root, check=True,
        capture_output=True, text=True, timeout=60)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(finalize_matcher)
    assert pickle.loads(blob) is finalize_matcher


def test_wrapper_routes_through_reexport(monkeypatch):
    # The matcher wrapper resolves finalize_matcher through
    # ack_matcher globals, so patching ack_matcher intercepts
    # it; patching the leaf does not (documented asymmetry).
    sentinel = ([("demoted",)], [("promoted",)])
    monkeypatch.setattr(
        ack_matcher, "finalize_matcher", lambda state: sentinel)
    matcher = ack_matcher.warning_acknowledgement_matcher([])
    assert matcher.finalize() is sentinel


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


def _fake_entry():
    return {
        "observed_count": 2, "excess_reasons": {},
        "guard_reasons": {}, "provisional": False,
        "column": "amount", "rule": "sum_equals",
    }


def test_leaf_deviation_demotion_round_trip():
    matches = _fake_matches()
    key1 = ("amount", "sum_equals", None, None, 1)
    key2 = ("amount", "sum_equals", None, None, 2)
    state = FinalizeState(
        matches, {1: _fake_entry()}, {1: [key1, key2]}, {},
        {key1: [(1, Decimal("10"))], key2: [(1, Decimal("30"))]},
        None, Decimal("25"),
    )
    demoted, promoted = finalize_matcher(state)
    # Largest deviation demoted first; 40 - 30 fits the cap.
    assert demoted == [key2] and promoted == []
    assert matches.aggregate_deviation_excess == 1
    assert matches.excess == 1
    assert matches.excess_by_ack == {1: 1}
    # Idempotent: a second call moves nothing.
    assert finalize_matcher(state) == ([], [])


def test_leaf_no_caps_is_noop_and_unfinalized():
    matches = _fake_matches()
    state = FinalizeState(
        matches, {}, {}, {}, {}, None, None)
    assert finalize_matcher(state) == ([], [])
    assert matches._finalized is False


def test_matcher_aggregate_cap_fair_reassignment():
    acks = [
        {"id": 1, "column_name": "channel", "rule": "allowed",
         "value": "partner", "ceiling": 10, "observed_count": 1},
        {"id": 2, "column_name": "region", "rule": "allowed",
         "value": "west", "ceiling": 10, "observed_count": 1},
    ]
    matcher = ack_matcher.warning_acknowledgement_matcher(
        acks, aggregate_cap=1)
    assert matcher("channel", "allowed", "partner", row=1)
    assert not matcher("region", "allowed", "west", row=2)
    demoted, promoted = matcher.finalize()
    assert demoted == [("channel", "allowed", None, None, 1)]
    assert promoted == [("region", "allowed", None, None, 2)]
    assert matcher.excess == 1
    assert matcher.excess_by_ack == {1: 1}
    assert matcher.finalize() == ([], [])


def test_matcher_deviation_cap_round_trip():
    acks = [
        {"id": 1, "column_name": "amount", "rule": "sum_equals",
         "value": None, "ceiling": 10, "observed_count": 3,
         "deviation_bound": "1000", "observed_deviation": "5"},
    ]
    matcher = ack_matcher.warning_acknowledgement_matcher(
        acks, aggregate_deviation_cap=Decimal("45"))
    assert matcher("amount", "sum_equals", None,
                   deviation="10", row=1)
    assert matcher("amount", "sum_equals", None,
                   deviation="30", row=2)
    assert matcher("amount", "sum_equals", None,
                   deviation="20", row=3)
    demoted, promoted = matcher.finalize()
    assert demoted == [("amount", "sum_equals", None, None, 2)]
    assert promoted == []
    assert matcher.aggregate_deviation_excess == 1
    assert matcher.excess == 1
    assert matcher.ack_info[1]["excess_reasons"] == {
        "aggregate_deviation_cap": 1}


def test_matcher_refill_after_deviation_demotion():
    # Both caps set: deviation demotion frees count-cap
    # headroom and the next aggregate-excess warning refills
    # it through the slot queue. Exercises the refill branch
    # (and slot_queue_times) end to end, then idempotence at
    # the matcher level.
    acks = [
        {"id": 1, "column_name": "amount", "rule": "sum_equals",
         "value": None, "ceiling": 100, "observed_count": 10,
         "deviation_bound": "10000", "observed_deviation": "1"},
    ]
    matcher = ack_matcher.warning_acknowledgement_matcher(
        acks, aggregate_cap=2,
        aggregate_deviation_cap=Decimal("25"),
        slot_queue_times={
            ("amount", "sum_equals"): "2026-01-01T00:00:00+00:00",
        })
    assert matcher("amount", "sum_equals", None,
                   deviation="20", row=1)
    assert matcher("amount", "sum_equals", None,
                   deviation="20", row=2)
    assert not matcher("amount", "sum_equals", None,
                       deviation="5", row=3)
    assert not matcher("amount", "sum_equals", None,
                       deviation="5", row=4)
    demoted, promoted = matcher.finalize()
    assert demoted == [("amount", "sum_equals", None, None, 1)]
    assert promoted == [("amount", "sum_equals", None, None, 3)]
    assert matcher.refill_credited == [1]
    assert matcher.aggregate_deviation_excess == 1
    assert matcher.aggregate_excess == 1
    assert matcher.excess == 2
    assert matcher.excess_by_ack == {1: 2}
    # Idempotent at the matcher level, slot queue included.
    assert matcher.finalize() == ([], [])
