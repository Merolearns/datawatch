"""Track UK pins: the matcher guard refusal leaf.

The ceiling and deviation guard decision of the factory's
matches closure lives in ack_matcher_guards as
_guard_refusal; ack_matcher binds it identically and the
closure resolves it through the ack_matcher module object
at call time. These pins hold the identity, the seam, the
factory global set, and the decision's round trips.
"""

import dis
import pickle
import subprocess
import sys
from pathlib import Path

import ack_matcher
import ack_matcher_factory
import ack_matcher_guards
import ack_matcher_sections

ROOT = Path(__file__).resolve().parent.parent

PINNED_GLOBALS = {
    "Decimal", "FinalizeState", "_ack_entry",
    "_ack_matcher_module", "_decimal_or_none",
    "_decimal_text", "_deviation_fired", "abs", "list",
}


def _ack(**kw):
    base = {
        "id": 1, "column_name": "amount", "rule": "sum_equals",
        "value": None, "group_value": None,
        "rule_fingerprint": "fp1", "ceiling": None,
        "observed_count": None, "deviation_bound": None,
        "observed_deviation": None,
        "deviation_bounds_by_group": None,
        "materiality_percent": None, "provisional": 0,
        "last_refill_at": "", "created_at": "2026-01-01T00:00:00",
    }
    base.update(kw)
    return base


def _entry(**kw):
    return ack_matcher_sections._ack_entry(_ack(**kw))


class _FakeMatches:
    def __init__(self, total):
        self.acknowledged_total = total


def _recording_excess(calls, result="REFUSAL"):
    def excess(entry, reason, key=None, also=()):
        calls.append((entry, reason, key, list(also)))
        return result
    return excess


def test_identity_at_ack_matcher_hop():
    assert ack_matcher._guard_refusal is (
        ack_matcher_guards._guard_refusal
    )


def test_module_home():
    assert (
        ack_matcher_guards._guard_refusal.__module__
        == "ack_matcher_guards"
    )


def test_factory_global_set_unchanged():
    found = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                found.add(ins.argval)
        for const in code.co_consts:
            if hasattr(const, "co_consts"):
                walk(const)

    walk(
        ack_matcher_factory
        .warning_acknowledgement_matcher.__code__
    )
    assert found == PINNED_GLOBALS


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_guards\n"
        "for name in ('ack_matcher', 'ack_matcher_factory',"
        " 'ack_core', 'ack_matcher_sections'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(
        ack_matcher_guards._guard_refusal, protocol=2
    )
    assert pickle.loads(blob) is ack_matcher_guards._guard_refusal


def test_no_guard_fires():
    calls = []
    entry = _entry(ceiling=5, observed_count=2)
    entry["matched"] = 2
    fired, refusal, full = ack_matcher_guards._guard_refusal(
        entry, None, None, None, None, _FakeMatches(0),
        _recording_excess(calls),
        ack_matcher_sections._deviation_fired,
    )
    assert fired is False
    assert refusal is None
    assert full is False
    assert calls == []


def test_ceiling_fires_alone():
    calls = []
    entry = _entry(ceiling=1, observed_count=1)
    entry["matched"] = 2
    fired, refusal, full = ack_matcher_guards._guard_refusal(
        entry, None, None, None, None, _FakeMatches(0),
        _recording_excess(calls),
        ack_matcher_sections._deviation_fired,
    )
    assert fired is True
    assert refusal == "REFUSAL"
    assert full is False
    assert calls == [(entry, "ceiling", None, [])]


def test_deviation_fires_alone():
    calls = []
    entry = _entry(
        ceiling=10, observed_count=3,
        deviation_bound="2", observed_deviation="1",
    )
    entry["matched"] = 1
    fired, refusal, full = ack_matcher_guards._guard_refusal(
        entry, None, "3", None, None, _FakeMatches(0),
        _recording_excess(calls),
        ack_matcher_sections._deviation_fired,
    )
    assert fired is True
    assert refusal == "REFUSAL"
    assert calls == [(entry, "deviation", None, [])]


def test_both_guards_fire_also_lists_deviation():
    calls = []
    entry = _entry(
        ceiling=0, observed_count=0,
        deviation_bound="2", observed_deviation="1",
    )
    entry["matched"] = 1
    fired, refusal, full = ack_matcher_guards._guard_refusal(
        entry, None, "3", None, None, _FakeMatches(0),
        _recording_excess(calls),
        ack_matcher_sections._deviation_fired,
    )
    assert fired is True
    assert calls == [(entry, "ceiling", None, ["deviation"])]


def test_aggregate_full_joins_also_and_passes_through():
    calls = []
    entry = _entry(ceiling=0, observed_count=0)
    entry["matched"] = 1
    fired, refusal, full = ack_matcher_guards._guard_refusal(
        entry, None, None, None, 4, _FakeMatches(4),
        _recording_excess(calls),
        ack_matcher_sections._deviation_fired,
    )
    assert fired is True
    assert full is True
    assert calls == [(entry, "ceiling", None, ["aggregate_cap"])]
    # No-fire path still reports the full aggregate state
    # for the credit step that follows.
    entry2 = _entry(ceiling=9, observed_count=1)
    entry2["matched"] = 0
    fired2, refusal2, full2 = (
        ack_matcher_guards._guard_refusal(
            entry2, None, None, None, 4, _FakeMatches(4),
            _recording_excess(calls),
            ack_matcher_sections._deviation_fired,
        )
    )
    assert fired2 is False
    assert refusal2 is None
    assert full2 is True


def test_seam_patch_on_ack_matcher_intercepts():
    seen = {}

    def spy(entry, group, deviation, expected, cap,
            matches, excess, deviation_fired):
        seen["entry"] = entry
        seen["cap"] = cap
        seen["deviation_fired"] = deviation_fired
        seen["excess"] = excess
        return True, "SPIED", False

    original = ack_matcher._guard_refusal
    ack_matcher._guard_refusal = spy
    try:
        m = ack_matcher.warning_acknowledgement_matcher(
            [_ack(ceiling=5, observed_count=2)],
            aggregate_cap=7,
        )
        result = m(
            "amount", "sum_equals", "10",
            rule_fingerprint="fp1",
        )
    finally:
        ack_matcher._guard_refusal = original
    assert result == "SPIED"
    assert seen["cap"] == 7
    assert seen["deviation_fired"] is (
        ack_matcher_sections._deviation_fired
    )
    assert callable(seen["excess"])
    assert seen["entry"]["ceiling"] == 5


def test_leaf_patch_does_not_reach_factory():
    original = ack_matcher_guards._guard_refusal

    def boom(*args):
        raise AssertionError("leaf patch reached the factory")

    ack_matcher_guards._guard_refusal = boom
    try:
        m = ack_matcher.warning_acknowledgement_matcher(
            [_ack(ceiling=5, observed_count=2)]
        )
        assert m(
            "amount", "sum_equals", "10",
            rule_fingerprint="fp1",
        ) is True
    finally:
        ack_matcher_guards._guard_refusal = original


def test_factory_round_trip_ceiling_and_deviation():
    m = ack_matcher.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)]
    )
    assert m(
        "amount", "sum_equals", "10", rule_fingerprint="fp1"
    ) is True
    # Ceiling reached: the guard refuses the second match.
    assert m(
        "amount", "sum_equals", "10", rule_fingerprint="fp1"
    ) is False
    assert m.excess == 1

    m2 = ack_matcher.warning_acknowledgement_matcher(
        [_ack(
            ceiling=10, observed_count=3,
            deviation_bound="2", observed_deviation="1",
        )]
    )
    assert m2(
        "amount", "sum_equals", "10", deviation="1.5",
        rule_fingerprint="fp1",
    ) is True
    assert m2(
        "amount", "sum_equals", "10", deviation="3",
        rule_fingerprint="fp1",
    ) is False
    assert m2.deviation_excess == 1
