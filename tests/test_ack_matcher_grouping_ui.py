"""Track UI pins: matcher entry grouping leaf.

The entry grouping at the head of the matcher factory
lives in ack_matcher_grouping as _group_ack_entries;
ack_matcher binds it identically and the factory resolves
it through the ack_matcher module object at call time.
These pins hold the identity chain, the factory global
set, both patch directions, leaf isolation, the leaf-path
pickle, and the grouping shapes themselves.
"""

import dis
import pickle
import subprocess
import sys
from pathlib import Path

import ack_matcher
import ack_matcher_factory
import ack_matcher_grouping
import ack_matcher_sections
from ack_matcher_grouping import _group_ack_entries

ROOT = Path(__file__).resolve().parent.parent


def _ack(**kw):
    ack = {
        "id": 1, "column_name": "amount", "rule": "not_empty",
        "value": "x", "group_value": None, "rule_fingerprint": None,
        "ceiling": 2, "observed_count": 1, "deviation_bound": None,
        "observed_deviation": None,
        "deviation_bounds_by_group": None,
        "materiality_percent": None, "provisional": 0,
        "last_refill_at": "", "created_at": "2026-01-01T00:00:00",
    }
    ack.update(kw)
    return ack


def test_leaf_binds_identically_on_ack_matcher():
    assert ack_matcher._group_ack_entries is _group_ack_entries


def test_module_home_is_the_leaf():
    assert _group_ack_entries.__module__ == "ack_matcher_grouping"


def test_factory_global_set_unchanged():
    names = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(ins.argval)
        for const in code.co_consts:
            if hasattr(const, "co_consts"):
                walk(const)

    walk(
        ack_matcher_factory.warning_acknowledgement_matcher
        .__code__
    )
    assert names == {
        "Decimal", "FinalizeState", "_ack_entry",
        "_ack_matcher_module", "_decimal_or_none",
        "_decimal_text", "_deviation_fired", "abs", "list",
    }


def test_ack_matcher_patch_intercepts_factory_grouping(monkeypatch):
    seen = {}

    def spy(acknowledgements, builder):
        seen["acks"] = acknowledgements
        seen["builder"] = builder
        return _group_ack_entries(acknowledgements, builder)

    monkeypatch.setattr(ack_matcher, "_group_ack_entries", spy)
    acks = [_ack(id=7)]
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        acks
    )
    assert seen["acks"] is acks
    assert seen["builder"] is ack_matcher_sections._ack_entry
    assert list(matcher.ack_info) == [7]
    assert matcher("amount", "not_empty", "x") is True


def test_leaf_patch_does_not_reach_factory(monkeypatch):
    def boom(acknowledgements, builder):
        raise AssertionError("leaf patch reached the factory")

    monkeypatch.setattr(
        ack_matcher_grouping, "_group_ack_entries", boom
    )
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(id=3)]
    )
    assert matcher("amount", "not_empty", "x") is True


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import ack_matcher_grouping\n"
        "assert 'ack_matcher' not in sys.modules\n"
        "assert 'ack_matcher_factory' not in sys.modules\n"
        "assert 'ack_core' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT,
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "isolated"


def test_pickle_by_leaf_path_protocol2():
    blob = pickle.dumps(_group_ack_entries, protocol=2)
    assert pickle.loads(blob) is _group_ack_entries


def test_direct_leaf_plain_grouping():
    acks = [_ack(id=1), _ack(id=2, value="y"), _ack(id=3)]
    groups, group_entries, ack_info = _group_ack_entries(
        acks, ack_matcher_sections._ack_entry
    )
    assert group_entries == {}
    assert list(groups) == [("amount", "not_empty")]
    bucket = groups[("amount", "not_empty")]
    assert [e["id"] for e in bucket] == [1, 2, 3]
    assert list(ack_info) == [1, 2, 3]
    assert bucket[0] is ack_info[1]
    assert bucket[2] is ack_info[3]


def test_direct_leaf_group_grouping():
    acks = [
        _ack(id=5, column_name="region", rule="sum_equals",
             value=None, group_value="north"),
        _ack(id=6, column_name="region", rule="sum_equals",
             value=None, group_value="south"),
        _ack(id=7, column_name="region", rule="sum_equals",
             value=None, group_value="north"),
    ]
    groups, group_entries, ack_info = _group_ack_entries(
        acks, ack_matcher_sections._ack_entry
    )
    assert groups == {}
    assert list(group_entries) == [
        ("region", "sum_equals", "north"),
        ("region", "sum_equals", "south"),
    ]
    north = group_entries[("region", "sum_equals", "north")]
    assert [e["id"] for e in north] == [5, 7]
    assert north[0] is ack_info[5]


def test_direct_leaf_whole_file_column_none():
    groups, group_entries, ack_info = _group_ack_entries(
        [_ack(id=9, column_name="", rule="row_count_band",
              value=None)],
        ack_matcher_sections._ack_entry,
    )
    assert list(groups) == [(None, "row_count_band")]
    assert ack_info[9]["column"] is None
    assert group_entries == {}


def test_direct_leaf_empty():
    groups, group_entries, ack_info = _group_ack_entries(
        [], ack_matcher_sections._ack_entry
    )
    assert groups == {}
    assert group_entries == {}
    assert ack_info == {}


def test_direct_leaf_fresh_containers():
    acks = [_ack(id=1)]
    first = _group_ack_entries(
        acks, ack_matcher_sections._ack_entry
    )
    second = _group_ack_entries(
        acks, ack_matcher_sections._ack_entry
    )
    assert first[0] is not second[0]
    assert first[2] is not second[2]
    assert (
        first[0][("amount", "not_empty")]
        is not second[0][("amount", "not_empty")]
    )
    first[2][99] = {}
    assert 99 not in second[2]


def test_factory_round_trip_group_and_plain():
    acks = [
        _ack(id=1),
        _ack(id=2, column_name="region", rule="sum_equals",
             value=None, group_value="north", ceiling=3,
             deviation_bound="5", observed_deviation="2"),
    ]
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        acks
    )
    assert matcher("amount", "not_empty", "x") is True
    assert matcher("amount", "not_empty", "z") is False
    assert matcher(
        "amount", "sum_equals", None, group="north",
        group_by="region", deviation="3", expected="100",
    ) is True
    assert matcher(
        "amount", "sum_equals", None, group="south",
        group_by="region", deviation="3", expected="100",
    ) is False
    assert list(matcher.ack_info) == [1, 2]
