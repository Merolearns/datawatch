"""Track UO pins: the matcher finalize setup lives in
ack_matcher_finalize_setup as _make_finalize.

The factory resolves it through the ack_matcher module
object at call time; the FinalizeState class and the
ack_matcher module object are passed from the factory
call site as explicit arguments, so the factory code
tree's global set is unchanged and the finalize wrapper
still resolves finalize_matcher through ack_matcher.
"""

import dis
import pickle
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import ack_matcher
import ack_matcher_factory
import ack_matcher_finalize
import ack_matcher_finalize_setup as leaf

ROOT = Path(__file__).resolve().parent.parent

PINNED_FACTORY_GLOBALS = {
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
        "materiality_percent": None, "provisional": False,
        "last_refill_at": "",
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

    walk(ack_matcher_factory.warning_acknowledgement_matcher.__code__)
    return names


def test_identity_at_ack_matcher_hop():
    assert ack_matcher._make_finalize is leaf._make_finalize


def test_module_home():
    assert leaf._make_finalize.__module__ == (
        "ack_matcher_finalize_setup"
    )


def test_factory_global_set_unchanged():
    assert _factory_globals() == PINNED_FACTORY_GLOBALS


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_finalize_setup\n"
        "for name in ('ack_matcher', 'ack_matcher_factory',"
        " 'ack_core', 'ack_matcher_finalize'):\n"
        "    assert name not in sys.modules, name\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "isolated"


def test_both_import_orders_subprocess():
    for first in ("ack_matcher", "ack_matcher_factory"):
        code = (
            f"import {first}\n"
            "import ack_matcher_factory as f\n"
            "ack = {'id': 1, 'column_name': 'amount',"
            " 'rule': 'not_null', 'value': None,"
            " 'group_value': None, 'rule_fingerprint': None,"
            " 'ceiling': 1, 'observed_count': 1,"
            " 'deviation_bound': None,"
            " 'observed_deviation': None,"
            " 'deviation_bounds_by_group': None,"
            " 'materiality_percent': None,"
            " 'provisional': False, 'last_refill_at': '',"
            " 'created_at': '2026-01-01T00:00:00Z'}\n"
            "m = f.warning_acknowledgement_matcher("
            "[ack], aggregate_cap=1)\n"
            "assert m('amount', 'not_null', 'x', row=1)\n"
            "assert m.finalize() == ([], [])\n"
            "print('ok')\n"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT,
            capture_output=True, text=True, check=True,
        )
        assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._make_finalize, protocol=2)
    assert pickle.loads(blob) is leaf._make_finalize


def test_direct_leaf_round_trip():
    seen = {}

    class FakeState:
        def __init__(self, *args):
            seen["args"] = args

    class FakeModule:
        @staticmethod
        def finalize_matcher(state):
            seen["state"] = state
            return ("demoted", "promoted")

    matches = object()
    ack_info = {1: {}}
    credited = {}
    agg_excess = {}
    dev_by_key = {}
    finalize = leaf._make_finalize(
        matches, ack_info, credited, agg_excess,
        dev_by_key, 3, Decimal("2"), {1: "t"},
        FakeState, FakeModule,
    )
    args = seen["args"]
    assert args[0] is matches
    assert args[1] is ack_info
    assert args[2] is credited
    assert args[3] is agg_excess
    assert args[4] is dev_by_key
    assert args[5] == 3
    assert args[6] == Decimal("2")
    assert args[7] == {1: "t"}
    assert finalize() == ("demoted", "promoted")
    assert isinstance(seen["state"], FakeState)


def test_seam_patch_on_ack_matcher_intercepts_factory(monkeypatch):
    seen = {}

    def spy(*args):
        seen["args"] = args
        return lambda: "sentinel-finalize"

    monkeypatch.setattr(ack_matcher, "_make_finalize", spy)
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)], aggregate_cap=1,
    )
    assert matcher.finalize() == "sentinel-finalize"
    args = seen["args"]
    assert args[0] is matcher
    assert args[1] is matcher.ack_info
    assert args[5] == 1
    assert args[8] is ack_matcher_finalize.FinalizeState
    assert args[9] is ack_matcher


def test_leaf_patch_does_not_reach_factory(monkeypatch):
    def raiser(*args):
        raise AssertionError("leaf patch reached the factory")

    monkeypatch.setattr(leaf, "_make_finalize", raiser)
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(ceiling=1, observed_count=1)], aggregate_cap=1,
    )
    assert matcher("amount", "not_null", "x", row=1)
    assert matcher.finalize() == ([], [])


def test_finalize_matcher_patch_intercepts_and_state_identity(
    monkeypatch,
):
    seen = {}

    def fake_finalize(state):
        seen["state"] = state
        return "sentinel-result"

    monkeypatch.setattr(
        ack_matcher, "finalize_matcher", fake_finalize
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(ceiling=2, observed_count=2)],
        aggregate_cap=5,
        slot_queue_times={1: "2026-01-02T00:00:00Z"},
    )
    assert matcher("amount", "not_null", "x", row=1)
    assert matcher.finalize() == "sentinel-result"
    state = seen["state"]
    assert isinstance(state, ack_matcher_finalize.FinalizeState)
    assert state.matches is matcher
    assert state.ack_info is matcher.ack_info
    assert state.aggregate_cap == 5
    assert state.aggregate_deviation_cap is None
    assert state.slot_queue_times == {
        1: "2026-01-02T00:00:00Z"
    }
    assert isinstance(state.credited_keys, dict)
    assert isinstance(state.aggregate_excess_keys, dict)
    assert isinstance(state.deviation_by_key, dict)


def test_factory_round_trip_aggregate_cap_finalize():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, ceiling=2, observed_count=2),
         _ack(id=2, column_name="name", ceiling=5,
              observed_count=1)],
        aggregate_cap=2,
    )
    assert matcher("amount", "not_null", "x", row=1)
    assert matcher("amount", "not_null", "y", row=2)
    # The aggregate cap is already full, so the third
    # warning is refused while streaming and tallied for
    # the finalize pass.
    assert not matcher("name", "not_null", "n", row=3)
    demoted, promoted = matcher.finalize()
    assert demoted == [("amount", "not_null", None, None, 2)]
    assert promoted == [("name", "not_null", None, None, 3)]
    assert matcher.finalize() == ([], [])


def test_factory_round_trip_no_caps_finalize_is_empty():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1)],
    )
    assert matcher("amount", "not_null", "x", row=1)
    assert matcher.finalize() == ([], [])
    assert matcher._finalized is False


def test_factory_round_trip_aggregate_deviation_cap():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=1, column_name="", rule="sum_equals",
              ceiling=10, observed_count=3,
              deviation_bound="5"),
         _ack(id=2, column_name="", rule="sum_equals",
              ceiling=10, observed_count=3,
              deviation_bound="5")],
        aggregate_deviation_cap=Decimal("5"),
    )
    assert matcher(None, "sum_equals", None, deviation="3",
                   row=1, expected="100")
    assert matcher(None, "sum_equals", None, deviation="4",
                   row=2, expected="100")
    demoted, promoted = matcher.finalize()
    assert demoted and not promoted
    assert matcher.aggregate_deviation_excess == len(demoted)
