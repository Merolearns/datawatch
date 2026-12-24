"""Track RJ pins: the excess tally lives in ack_matcher_excess
as _tally_excess; ack_matcher binds it identically, and the
factory's nested _excess delegate resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._tally_excess intercepts tallying for factory
matchers and patching the leaf name does not. The factory's
loaded-global surface is unchanged from track QF.
"""
import dis
import pickle
import subprocess
import sys
import types
from decimal import Decimal
from pathlib import Path

import ack_matcher
import ack_matcher_excess as leaf
import ack_matcher_factory as factory

ROOT = Path(__file__).resolve().parent.parent


def _ack(**kw):
    base = {
        "id": 1,
        "column_name": "email",
        "rule": "not_null",
        "value": None,
    }
    base.update(kw)
    return base


def _fake_matches():
    return types.SimpleNamespace(
        excess=0,
        excess_by_ack={},
        aggregate_excess=0,
        deviation_excess=0,
        aggregate_deviation_excess=0,
        provisional_excess=0,
    )


def _entry(**kw):
    entry = {
        "id": 3,
        "excess_reasons": {},
        "guard_reasons": {},
        "provisional": False,
    }
    entry.update(kw)
    return entry


def test_leaf_module_home():
    assert leaf._tally_excess.__module__ == "ack_matcher_excess"


def test_ack_matcher_binding_identity():
    assert ack_matcher._tally_excess is leaf._tally_excess


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import ack_matcher_excess; "
        "assert 'ack_matcher' not in sys.modules; "
        "assert 'ack_matcher_factory' not in sys.modules; "
        "assert 'ack_core' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT), check=True,
    )


def test_both_import_orders_subprocess():
    for first in ("ack_matcher_excess", "ack_matcher_factory",
                  "ack_matcher"):
        code = (
            f"import {first}; import ack_matcher, "
            "ack_matcher_excess; "
            "assert ack_matcher._tally_excess "
            "is ack_matcher_excess._tally_excess"
        )
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT), check=True,
        )


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._tally_excess, protocol=2)
    assert pickle.loads(blob) is leaf._tally_excess


def test_direct_tally_reasons():
    fake = _fake_matches()
    keys = {}
    entry = _entry(provisional=True)
    assert leaf._tally_excess(
        fake, keys, entry, "ceiling", also=("deviation",)
    ) is False
    assert fake.excess == 1
    assert fake.excess_by_ack == {3: 1}
    assert entry["excess_reasons"] == {"ceiling": 1}
    assert entry["guard_reasons"] == {
        "ceiling": 1, "deviation": 1,
    }
    assert fake.provisional_excess == 1

    assert leaf._tally_excess(
        fake, keys, entry, "deviation"
    ) is False
    assert fake.deviation_excess == 1

    key = ("email", "not_null", None, None, 4)
    assert leaf._tally_excess(
        fake, keys, entry, "aggregate_cap", key
    ) is False
    assert fake.aggregate_excess == 1
    assert keys == {3: [key]}

    assert leaf._tally_excess(
        fake, keys, entry, "aggregate_cap"
    ) is False
    assert fake.aggregate_excess == 2
    assert keys == {3: [key]}

    assert leaf._tally_excess(
        fake, keys, entry, "aggregate_deviation_cap"
    ) is False
    assert fake.aggregate_deviation_excess == 1
    assert fake.excess == 5
    assert entry["excess_reasons"] == {
        "ceiling": 1,
        "deviation": 1,
        "aggregate_cap": 2,
        "aggregate_deviation_cap": 1,
    }


def test_factory_ceiling_round_trip():
    matcher = factory.warning_acknowledgement_matcher(
        [_ack(ceiling=2, observed_count=2)]
    )
    results = [matcher("email", "not_null", "x")
               for _ in range(5)]
    assert results == [True, True, False, False, False]
    assert matcher.excess == 3
    assert matcher.excess_by_ack == {1: 3}
    entry = matcher.ack_info[1]
    assert entry["excess_reasons"] == {"ceiling": 3}
    assert entry["guard_reasons"] == {"ceiling": 3}
    assert matcher.acknowledged_total == 2


def test_factory_deviation_and_aggregate_cap_round_trip():
    matcher = factory.warning_acknowledgement_matcher([_ack(
        id=2, column_name="total", rule="sum_equals",
        ceiling=10, observed_count=1,
        deviation_bound="5", observed_deviation="3",
    )])
    assert matcher(
        "total", "sum_equals", None, deviation=Decimal("10")
    ) is False
    assert matcher(
        "total", "sum_equals", None, deviation=Decimal("4")
    ) is True
    assert matcher.deviation_excess == 1
    assert matcher.ack_info[2]["excess_reasons"] == {
        "deviation": 1,
    }

    matcher = factory.warning_acknowledgement_matcher(
        [
            _ack(id=3, ceiling=10, observed_count=1),
            _ack(id=4, column_name="name", ceiling=10,
                 observed_count=1),
        ],
        aggregate_cap=3,
    )
    results = [
        matcher("email", "not_null", "x"),
        matcher("name", "not_null", "y"),
        matcher("email", "not_null", "x"),
        matcher("name", "not_null", "y"),
    ]
    assert results == [True, True, True, False]
    assert matcher.aggregate_excess == 1
    assert matcher.excess_by_ack == {4: 1}
    matcher.finalize()


def test_patch_ack_matcher_tally_intercepts(monkeypatch):
    calls = []

    def stub(matches, keys, entry, reason, key=None, also=()):
        calls.append((entry["id"], reason))
        return False

    monkeypatch.setattr(ack_matcher, "_tally_excess", stub)
    matcher = factory.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)]
    )
    assert matcher("email", "not_null", "x") is True
    assert matcher("email", "not_null", "x") is False
    assert calls == [(1, "ceiling")]
    assert matcher.excess == 0


def test_patch_leaf_tally_does_not_intercept(monkeypatch):
    def stub(matches, keys, entry, reason, key=None, also=()):
        raise AssertionError("leaf patch must not intercept")

    monkeypatch.setattr(leaf, "_tally_excess", stub)
    matcher = factory.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)]
    )
    assert matcher("email", "not_null", "x") is True
    assert matcher("email", "not_null", "x") is False
    assert matcher.excess == 1


def test_factory_global_names_unchanged():
    names = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(ins.argval)
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    walk(factory.warning_acknowledgement_matcher.__code__)
    assert names == {
        "Decimal", "FinalizeState", "_ack_entry",
        "_ack_matcher_module", "_decimal_or_none",
        "_decimal_text", "_deviation_fired", "abs", "list",
    }


def test_finalize_seam_preserved(monkeypatch):
    seen = []

    def stub(state):
        seen.append(state)
        return "finalized"

    monkeypatch.setattr(ack_matcher, "finalize_matcher", stub)
    matcher = factory.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)]
    )
    assert matcher.finalize() == "finalized"
    assert len(seen) == 1
    assert seen[0].matches is matcher
