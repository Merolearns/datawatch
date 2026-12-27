"""Track UQ pins: the excess tally delegate setup lives in
ack_matcher_excess_setup as _make_excess. ack_matcher binds
it identically, and the factory resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._make_excess intercepts delegate setup for
factory matchers and patching the leaf name does not. The
delegate the leaf builds still resolves _tally_excess
through the ack_matcher module object at call time, so
patching ack_matcher._tally_excess keeps intercepting
tallying exactly as it did for the nested original.
"""

import dis
import os
import pickle
import subprocess
import sys
from decimal import Decimal

import ack_matcher
import ack_matcher_excess
import ack_matcher_excess_setup
import ack_matcher_factory
from ack_matcher_excess_setup import _make_excess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PINNED_GLOBALS = {
    "Decimal", "FinalizeState", "_ack_entry",
    "_ack_matcher_module", "_decimal_or_none",
    "_decimal_text", "_deviation_fired", "abs", "list",
}


def _ack(**kw):
    base = {
        "id": 1, "column_name": "amount", "rule": "not_null",
        "value": None, "group_value": None,
        "rule_fingerprint": None, "ceiling": None,
        "observed_count": None, "deviation_bound": None,
        "observed_deviation": None,
        "deviation_bounds_by_group": None,
        "materiality_percent": None, "provisional": 0,
        "last_refill_at": None,
        "created_at": "2026-01-01T00:00:00Z",
    }
    base.update(kw)
    return base


def _factory_globals():
    names = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(ins.argval)
        for const in code.co_consts:
            if hasattr(const, "co_code"):
                walk(const)

    walk(
        ack_matcher_factory
        .warning_acknowledgement_matcher.__code__
    )
    return names


def test_identity_at_ack_matcher_hop():
    assert ack_matcher._make_excess is _make_excess
    assert (
        ack_matcher._make_excess
        is ack_matcher_excess_setup._make_excess
    )


def test_module_home():
    assert _make_excess.__module__ == "ack_matcher_excess_setup"


def test_factory_global_set_unchanged():
    assert _factory_globals() == PINNED_GLOBALS


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_excess_setup\n"
        "for name in ('ack_matcher', 'ack_matcher_factory',"
        " 'ack_core', 'ack_matcher_excess'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_both_import_orders_subprocess():
    for first in ("ack_matcher_excess_setup", "ack_matcher"):
        code = (
            "import %s\n"
            "from ack_matcher_factory import"
            " warning_acknowledgement_matcher\n"
            "m = warning_acknowledgement_matcher([])\n"
            "assert m('amount', 'not_null', 'x') is False\n"
            "print('ok')\n" % first
        )
        out = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT,
            capture_output=True, text=True, timeout=60,
        )
        assert out.returncode == 0, out.stderr
        assert "ok" in out.stdout


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(_make_excess, protocol=2)
    assert pickle.loads(blob) is _make_excess
    code = (
        "import pickle, sys\n"
        "fn = pickle.loads(sys.stdin.buffer.read())\n"
        "assert fn.__module__ =="
        " 'ack_matcher_excess_setup', fn.__module__\n"
        "import ack_matcher_excess_setup\n"
        "assert fn is ack_matcher_excess_setup._make_excess\n"
        "print('pickled')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, input=blob,
        capture_output=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert b"pickled" in out.stdout


def test_direct_leaf_round_trip_records_exact_arguments():
    calls = []

    class FakeModule:
        @staticmethod
        def _tally_excess(matches, key_map, entry, reason,
                          key, also):
            calls.append(
                (matches, key_map, entry, reason, key, also)
            )
            return "tallied"

    matches = object()
    key_map = {}
    delegate = _make_excess(matches, key_map, FakeModule)
    entry = {"id": 7}
    result = delegate(entry, "ceiling", key=("a", "b"),
                      also=("deviation",))
    assert result == "tallied"
    assert calls == [
        (matches, key_map, entry, "ceiling", ("a", "b"),
         ("deviation",))
    ]
    # Defaults: key None, also empty tuple.
    delegate(entry, "aggregate_cap")
    assert calls[-1][4] is None
    assert calls[-1][5] == ()


def test_direct_leaf_delegates_are_independent():
    seen = []

    class FakeModule:
        @staticmethod
        def _tally_excess(matches, key_map, entry, reason,
                          key, also):
            seen.append(key_map)

    map_a, map_b = {}, {}
    first = _make_excess(object(), map_a, FakeModule)
    second = _make_excess(object(), map_b, FakeModule)
    assert first is not second
    first({"id": 1}, "ceiling")
    second({"id": 2}, "ceiling")
    assert seen == [map_a, map_b]


def test_setup_seam_intercepts_factory(monkeypatch):
    real = ack_matcher._make_excess
    seen = []

    def stub(matches, key_map, module):
        seen.append((matches, key_map, module))
        return real(matches, key_map, module)

    monkeypatch.setattr(ack_matcher, "_make_excess", stub)
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=1, observed_count=1)]
    )
    assert len(seen) == 1
    built_matches, key_map, module = seen[0]
    assert built_matches is matcher
    assert isinstance(key_map, dict)
    assert module is ack_matcher
    # The matcher built through the stub still tallies.
    assert matcher("amount", "not_null", "x") is True
    assert matcher("amount", "not_null", "y") is False
    assert matcher.excess == 1


def test_leaf_patch_does_not_reach_factory(monkeypatch):
    def boom(*args):
        raise AssertionError("leaf patch reached the factory")

    monkeypatch.setattr(
        ack_matcher_excess_setup, "_make_excess", boom
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=1, observed_count=1)]
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher("amount", "not_null", "y") is False
    assert matcher.excess == 1


def test_tally_seam_still_intercepts(monkeypatch):
    real = ack_matcher_excess._tally_excess
    seen = []

    def stub(matches, key_map, entry, reason, key=None,
             also=()):
        seen.append((matches, entry["id"], reason))
        return real(matches, key_map, entry, reason, key,
                    also)

    monkeypatch.setattr(ack_matcher, "_tally_excess", stub)
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=1, observed_count=1)]
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher("amount", "not_null", "y") is False
    assert matcher("amount", "not_null", "z") is False
    assert matcher.excess == 2
    assert [row[2] for row in seen] == ["ceiling", "ceiling"]
    assert all(row[0] is matcher for row in seen)


def test_factory_round_trip_ceiling():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=1, observed_count=1)]
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher("amount", "not_null", "y") is False
    assert matcher("amount", "not_null", "z") is False
    assert matcher.excess == 2
    assert matcher.ack_info[1]["excess_reasons"] == {
        "ceiling": 2
    }


def test_factory_round_trip_aggregate_cap():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=5, observed_count=1),
         _ack(id=2, column_name="name", ceiling=5,
              observed_count=1)],
        aggregate_cap=1,
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher("name", "not_null", "y") is False
    assert matcher("amount", "not_null", "z") is False
    assert matcher.aggregate_excess == 2


def test_factory_round_trip_deviation():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, column_name="", rule="sum_equals",
              ceiling=5, observed_count=1,
              deviation_bound="10", observed_deviation="3")]
    )
    assert matcher(None, "sum_equals", None,
                   deviation=Decimal("4")) is True
    assert matcher(None, "sum_equals", None,
                   deviation=Decimal("25")) is False
    assert matcher(None, "sum_equals", None,
                   deviation=None) is False
    assert matcher.deviation_excess == 2
