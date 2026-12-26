"""Track UM pins: the legacy backfill block of the matches
closure lives in ack_matcher_backfill as
_backfill_legacy_deviation. ack_matcher binds it
identically; the factory resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._backfill_legacy_deviation intercepts the
backfill for factory matchers and patching the leaf name
does not. The block's three factory module names (the
decimal parser, the Decimal class, and the abs builtin)
are passed from the factory call site as explicit
arguments, so the factory code tree's global set is
unchanged by the move.
"""

import builtins
import dis
import pickle
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import ack_core
import ack_matcher
import ack_matcher_backfill
import ack_matcher_factory

REPO_ROOT = Path(__file__).resolve().parent.parent

PINNED_FACTORY_GLOBALS = {
    "Decimal", "FinalizeState", "_ack_entry",
    "_ack_matcher_module", "_decimal_or_none",
    "_decimal_text", "_deviation_fired", "abs", "list",
}


def _ack(**over):
    base = {
        "id": 1,
        "column_name": "total",
        "rule": "sum_equals",
        "value": None,
        "group_value": None,
        "rule_fingerprint": None,
        "ceiling": None,
        "observed_count": 3,
        "deviation_bound": None,
        "observed_deviation": None,
        "deviation_bounds_by_group": None,
        "materiality_percent": None,
        "provisional": False,
        "last_refill_at": "",
        "created_at": "2026-01-01T00:00:00Z",
    }
    base.update(over)
    return base


def _entry(legacy=True):
    return {"legacy": legacy, "backfill_deviations": {}}


def _global_set(code):
    names = set()
    for instr in dis.get_instructions(code):
        if instr.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            names.add(instr.argval)
    for const in code.co_consts:
        if hasattr(const, "co_name"):
            names |= _global_set(const)
    return names


def test_leaf_identity_at_ack_matcher_hop():
    assert (
        ack_matcher._backfill_legacy_deviation
        is ack_matcher_backfill._backfill_legacy_deviation
    )


def test_module_home():
    assert (
        ack_matcher_backfill._backfill_legacy_deviation
        .__module__
        == "ack_matcher_backfill"
    )


def test_factory_global_set_unchanged():
    assert _global_set(
        ack_matcher_factory
        .warning_acknowledgement_matcher.__code__
    ) == PINNED_FACTORY_GLOBALS


def test_leaf_isolation_subprocess():
    script = (
        "import sys\n"
        "import ack_matcher_backfill\n"
        "for name in ('ack_matcher', 'ack_matcher_factory',"
        " 'ack_core'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path():
    fn = ack_matcher_backfill._backfill_legacy_deviation
    assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_direct_non_legacy_untouched():
    entry = _entry(legacy=False)
    ack_matcher_backfill._backfill_legacy_deviation(
        entry, None, "-9", ack_core._decimal_or_none,
        Decimal, builtins.abs,
    )
    assert entry["backfill_deviations"] == {}


def test_direct_none_deviation_records_zero():
    entry = _entry()
    ack_matcher_backfill._backfill_legacy_deviation(
        entry, "north", None, ack_core._decimal_or_none,
        Decimal, builtins.abs,
    )
    assert entry["backfill_deviations"] == {
        "north": Decimal(0)
    }


def test_direct_largest_abs_wins():
    entry = _entry()
    call = ack_matcher_backfill._backfill_legacy_deviation
    call(entry, None, "-9", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    call(entry, None, "3", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    assert entry["backfill_deviations"][None] == Decimal("-9")
    call(entry, None, "-12", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    assert entry["backfill_deviations"][None] == Decimal("-12")
    call(entry, None, "12", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    assert entry["backfill_deviations"][None] == Decimal("-12")


def test_direct_per_group_keys():
    entry = _entry()
    call = ack_matcher_backfill._backfill_legacy_deviation
    call(entry, "north", "4", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    call(entry, "south", "-7", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    call(entry, None, "1", ack_core._decimal_or_none,
         Decimal, builtins.abs)
    assert entry["backfill_deviations"] == {
        "north": Decimal("4"),
        "south": Decimal("-7"),
        None: Decimal("1"),
    }


def test_direct_arguments_are_the_ones_used():
    seen = []

    def fake_decimal(value):
        seen.append(("decimal", value))
        return ("D", value)

    def fake_abs(value):
        seen.append(("abs", value))
        return builtins.abs(value)

    entry = _entry()
    ack_matcher_backfill._backfill_legacy_deviation(
        entry, None, None, lambda v: None, fake_decimal,
        fake_abs,
    )
    assert entry["backfill_deviations"][None] == ("D", 0)
    entry = _entry()
    ack_matcher_backfill._backfill_legacy_deviation(
        entry, None, "ignored", lambda v: Decimal("-6"),
        fake_decimal, fake_abs,
    )
    assert entry["backfill_deviations"][None] == Decimal("-6")
    assert ("abs", Decimal("-6")) not in seen
    ack_matcher_backfill._backfill_legacy_deviation(
        entry, None, "ignored", lambda v: Decimal("2"),
        fake_decimal, fake_abs,
    )
    assert ("abs", Decimal("2")) in seen
    assert entry["backfill_deviations"][None] == Decimal("-6")


def test_seam_patch_on_ack_matcher_intercepts(monkeypatch):
    calls = []

    def recorder(entry, group, deviation, parser, dec, ab):
        calls.append((entry, group, deviation, parser, dec, ab))

    monkeypatch.setattr(
        ack_matcher, "_backfill_legacy_deviation", recorder
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1)]
    )
    assert matcher("total", "sum_equals", "x", deviation="-9")
    assert len(calls) == 1
    entry, group, deviation, parser, dec, ab = calls[0]
    assert entry is matcher.ack_info[1]
    assert group is None
    assert deviation == "-9"
    assert parser is ack_core._decimal_or_none
    assert dec is Decimal
    assert ab is builtins.abs
    # The recorder replaced the step, so nothing backfilled.
    assert matcher.ack_info[1]["backfill_deviations"] == {}


def test_leaf_patch_does_not_reach_factory(monkeypatch):
    def boom(*args):
        raise AssertionError("leaf patch reached the factory")

    monkeypatch.setattr(
        ack_matcher_backfill, "_backfill_legacy_deviation",
        boom,
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1)]
    )
    assert matcher("total", "sum_equals", "x", deviation="-9")
    assert matcher.ack_info[1]["backfill_deviations"] == {
        None: Decimal("-9")
    }


def test_factory_round_trip_legacy_and_nonlegacy():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1)]
    )
    assert matcher("total", "sum_equals", "x", deviation="-9")
    assert matcher("total", "sum_equals", "x", deviation="3")
    assert matcher.ack_info[1]["backfill_deviations"] == {
        None: Decimal("-9")
    }
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=2, ceiling=2, deviation_bound="5",
              observed_deviation="1")]
    )
    assert matcher("total", "sum_equals", "x", deviation="3")
    assert matcher.ack_info[2]["backfill_deviations"] == {}
