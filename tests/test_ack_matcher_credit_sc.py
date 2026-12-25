"""Track SC pins: the matcher credit step in ack_matcher_credit.

The credit tail of the factory's matches closure (deviation
bookkeeping, aggregate-cap excess, credit counting) lives in
the ack_matcher_credit leaf as _record_match_credit. The
closure resolves it through the ack_matcher module object at
call time, so patching ack_matcher._record_match_credit
intercepts crediting for factory matchers and patching the
leaf name does not. These pins hold the identity chain, the
module home, the leaf isolation, the pickle path, the
factory bytecode global set the QF pin depends on, the
credit round trips, and the patch asymmetry in both
directions.
"""

import dis
import pickle
import subprocess
import sys
from decimal import Decimal
from types import SimpleNamespace

import ack_matcher
import ack_matcher_credit
import ack_matcher_factory
from ack_matcher_credit import _record_match_credit


def _ack(**overrides):
    ack = {
        "id": 1,
        "column_name": "amount",
        "rule": "not_null",
        "value": None,
        "ceiling": 10,
        "observed_count": 1,
    }
    ack.update(overrides)
    return ack


def test_reexport_identity():
    assert ack_matcher._record_match_credit is _record_match_credit


def test_module_home():
    assert _record_match_credit.__module__ == "ack_matcher_credit"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_credit\n"
        "assert 'ack_matcher' not in sys.modules\n"
        "assert 'ack_matcher_factory' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(_record_match_credit, protocol=2)
    assert pickle.loads(blob) is _record_match_credit


def test_factory_global_name_set_preserved():
    names = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(ins.argval)
        for const in code.co_consts:
            if hasattr(const, "co_consts"):
                walk(const)

    walk(ack_matcher_factory.warning_acknowledgement_matcher.__code__)
    assert names == {
        "Decimal", "FinalizeState", "_ack_entry",
        "_ack_matcher_module", "_decimal_or_none",
        "_decimal_text", "_deviation_fired", "abs", "list",
    }


def _leaf_harness(aggregate_full=False, aggregate_cap=None,
                  aggregate_deviation_cap=None):
    matches = SimpleNamespace(acknowledged_total=0)
    entry = {"id": 7}
    key = ("amount", "not_null", None, None, 3)
    deviation_by_key = {}
    credited_keys = {}
    excess_calls = []

    def excess(entry_, reason, key_):
        excess_calls.append((entry_, reason, key_))
        return False

    result = _record_match_credit(
        matches, entry, key, "3.5", aggregate_full,
        aggregate_cap, aggregate_deviation_cap,
        deviation_by_key, credited_keys, excess,
    )
    return result, matches, deviation_by_key, credited_keys, excess_calls


def test_leaf_credit_round_trip():
    result, matches, deviation_by_key, credited_keys, calls = (
        _leaf_harness(aggregate_cap=5)
    )
    assert result is True
    assert matches.acknowledged_total == 1
    assert deviation_by_key == {
        ("amount", "not_null", None, None, 3): [(7, Decimal("3.5"))],
    }
    assert credited_keys == {7: [("amount", "not_null", None, None, 3)]}
    assert calls == []


def test_leaf_no_caps_records_no_credited_key():
    result, matches, deviation_by_key, credited_keys, calls = (
        _leaf_harness()
    )
    assert result is True
    assert matches.acknowledged_total == 1
    assert credited_keys == {}
    assert deviation_by_key != {}


def test_leaf_aggregate_full_tallies_after_deviation_record():
    result, matches, deviation_by_key, credited_keys, calls = (
        _leaf_harness(aggregate_full=True, aggregate_cap=1)
    )
    assert result is False
    assert matches.acknowledged_total == 0
    assert credited_keys == {}
    # The deviation is recorded before the excess tally, so
    # the aggregate deviation cap still sees this warning.
    assert deviation_by_key != {}
    assert calls == [
        ({"id": 7}, "aggregate_cap",
         ("amount", "not_null", None, None, 3)),
    ]


def test_leaf_no_deviation_records_nothing():
    matches = SimpleNamespace(acknowledged_total=0)
    deviation_by_key = {}
    credited_keys = {}
    result = _record_match_credit(
        matches, {"id": 2}, ("c", "r", None, None, None), None,
        False, 5, None, deviation_by_key, credited_keys,
        lambda entry, reason, key: False,
    )
    assert result is True
    assert deviation_by_key == {}
    assert credited_keys == {2: [("c", "r", None, None, None)]}


def test_factory_matcher_credit_round_trip():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack()], aggregate_cap=1,
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher.acknowledged_total == 1
    # Cap full: the credit step tallies an aggregate excess.
    assert matcher("amount", "not_null", "y") is False
    assert matcher.acknowledged_total == 1
    assert matcher.aggregate_excess == 1
    assert matcher.excess == 1
    assert matcher.excess_by_ack == {1: 1}
    assert matcher.ack_info[1]["excess_reasons"] == {
        "aggregate_cap": 1,
    }


def test_patch_on_ack_matcher_intercepts(monkeypatch):
    seen = []

    def stub(*args):
        seen.append(args)
        return "credited-stub"

    monkeypatch.setattr(
        ack_matcher, "_record_match_credit", stub,
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack()],
    )
    assert matcher("amount", "not_null", "x") == "credited-stub"
    assert len(seen) == 1


def test_patch_on_leaf_does_not_reach_factory(monkeypatch):
    def stub(*args):
        raise AssertionError("leaf patch must not govern")

    monkeypatch.setattr(
        ack_matcher_credit, "_record_match_credit", stub,
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack()],
    )
    assert matcher("amount", "not_null", "x") is True
    assert matcher.acknowledged_total == 1
