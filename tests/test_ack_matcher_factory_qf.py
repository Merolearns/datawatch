"""Track QF pins: the matcher factory lives in
ack_matcher_factory; ack_matcher re-exports it identically,
and the finalize patch seam still runs through ack_matcher.
"""

import pickle
import subprocess
import sys

import ack_matcher
import ack_matcher_factory as leaf


def _ack(**overrides):
    ack = {
        "id": 1,
        "column_name": "amount",
        "rule": "required",
        "value": None,
        "ceiling": 10,
        "observed_count": 3,
    }
    ack.update(overrides)
    return ack


def test_factory_identity_chain():
    assert (
        leaf.warning_acknowledgement_matcher
        is ack_matcher.warning_acknowledgement_matcher
    )
    import acks
    import store

    assert (
        acks.warning_acknowledgement_matcher
        is leaf.warning_acknowledgement_matcher
    )
    assert (
        store.warning_acknowledgement_matcher
        is leaf.warning_acknowledgement_matcher
    )


def test_leaf_collaborators_are_canonical():
    import ack_core
    import ack_matcher_finalize
    import ack_matcher_sections

    assert leaf._decimal_or_none is ack_core._decimal_or_none
    assert leaf._decimal_text is ack_core._decimal_text
    assert leaf._ack_entry is ack_matcher_sections._ack_entry
    assert (
        leaf._deviation_fired
        is ack_matcher_sections._deviation_fired
    )
    assert (
        leaf.FinalizeState is ack_matcher_finalize.FinalizeState
    )


def test_both_import_orders_work():
    for first in ("ack_matcher_factory", "ack_matcher"):
        code = (
            "import sys; import %s; import ack_matcher; "
            "import ack_matcher_factory; "
            "assert ack_matcher.warning_acknowledgement_matcher "
            "is ack_matcher_factory.warning_acknowledgement_matcher"
            % first
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_and_old_path():
    blob = pickle.dumps(leaf.warning_acknowledgement_matcher)
    assert pickle.loads(blob) is leaf.warning_acknowledgement_matcher
    old = (
        b"cack_matcher\nwarning_acknowledgement_matcher\n."
    )
    assert (
        pickle.loads(old)
        is leaf.warning_acknowledgement_matcher
    )


def test_finalize_seam_runs_through_ack_matcher(monkeypatch):
    seen = []

    def stub(state):
        seen.append(state)
        return ("demoted", "promoted")

    monkeypatch.setattr(ack_matcher, "finalize_matcher", stub)
    matcher = leaf.warning_acknowledgement_matcher([_ack()])
    assert matcher.finalize() == ("demoted", "promoted")
    assert len(seen) == 1
    assert seen[0].matches is matcher


def test_finalize_seam_leaf_name_does_not_intercept(monkeypatch):
    def stub(state):  # pragma: no cover - must never run
        raise AssertionError("leaf patch intercepted finalize")

    monkeypatch.setattr(leaf, "finalize_matcher", stub, raising=False)
    matcher = leaf.warning_acknowledgement_matcher([_ack()])
    assert matcher("amount", "required", "x") is True
    assert matcher.finalize() == ([], [])


def test_value_specific_ack_matches_only_that_value():
    matcher = leaf.warning_acknowledgement_matcher(
        [_ack(value="42")]
    )
    assert matcher("amount", "required", "42") is True
    assert matcher("amount", "required", "43") is False
    assert matcher("other", "required", "42") is False


def test_ceiling_excess_tallied_with_reason():
    matcher = leaf.warning_acknowledgement_matcher(
        [_ack(ceiling=1)]
    )
    assert matcher("amount", "required", "a") is True
    assert matcher("amount", "required", "b") is False
    assert matcher.excess == 1
    assert matcher.excess_by_ack == {1: 1}
    info = matcher.ack_info[1]
    assert info["excess_reasons"] == {"ceiling": 1}
    assert info["matched"] == 2


def test_legacy_ack_records_backfill_deviation():
    matcher = leaf.warning_acknowledgement_matcher(
        [_ack(ceiling=None, observed_count=None)]
    )
    assert matcher(
        "amount", "required", "a", deviation="5"
    ) is True
    assert matcher(
        "amount", "required", "b", deviation="-9"
    ) is True
    info = matcher.ack_info[1]
    from decimal import Decimal

    assert info["backfill_deviations"][None] == Decimal("-9")


def test_per_group_ack_matches_only_its_group():
    matcher = leaf.warning_acknowledgement_matcher(
        [
            _ack(
                id=7, column_name="region",
                rule="group_sum_equals", group_value="west",
                ceiling=5, observed_count=1,
                deviation_bound="10", observed_deviation="2",
            )
        ]
    )
    assert matcher(
        "region", "group_sum_equals", "v",
        group="west", group_by="region", deviation="3",
    ) is True
    assert matcher(
        "region", "group_sum_equals", "v",
        group="east", group_by="region", deviation="3",
    ) is False


def test_aggregate_cap_excess_reason():
    matcher = leaf.warning_acknowledgement_matcher(
        [_ack(id=1), _ack(id=2, column_name="other")],
        aggregate_cap=1,
    )
    assert matcher("amount", "required", "a") is True
    assert matcher("other", "required", "b") is False
    assert matcher.aggregate_excess == 1
    assert matcher.ack_info[2]["excess_reasons"] == {
        "aggregate_cap": 1
    }


def test_deviation_bound_excess_reason():
    matcher = leaf.warning_acknowledgement_matcher(
        [
            _ack(
                rule="sum_equals", deviation_bound="10",
                observed_deviation="4",
            )
        ]
    )
    assert matcher(
        "amount", "sum_equals", "v", deviation="8"
    ) is True
    assert matcher(
        "amount", "sum_equals", "v", deviation="25"
    ) is False
    assert matcher.deviation_excess == 1
    assert matcher.ack_info[1]["excess_reasons"] == {
        "deviation": 1
    }


def test_finalize_round_trip_and_idempotent():
    matcher = leaf.warning_acknowledgement_matcher(
        [_ack(id=1), _ack(id=2, column_name="other")],
        aggregate_cap=1,
    )
    assert matcher("amount", "required", "a") is True
    assert matcher("other", "required", "b") is False
    first = matcher.finalize()
    assert isinstance(first, tuple) and len(first) == 2
    assert matcher._finalized is True
    assert matcher.finalize() == ([], [])


def test_factory_globals_inventory():
    import dis
    import types
    from decimal import Decimal

    import ack_core
    import ack_matcher_finalize
    import ack_matcher_sections

    names = set()

    def walk(code):
        for ins in dis.get_instructions(code):
            if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(ins.argval)
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    walk(leaf.warning_acknowledgement_matcher.__code__)
    assert names == {
        "Decimal", "FinalizeState", "_ack_entry",
        "_ack_matcher_module", "_decimal_or_none",
        "_decimal_text", "_deviation_fired", "abs", "list",
    }
    assert leaf.Decimal is Decimal
    assert leaf.FinalizeState is ack_matcher_finalize.FinalizeState
    assert leaf._ack_entry is ack_matcher_sections._ack_entry
    assert leaf._deviation_fired is (
        ack_matcher_sections._deviation_fired
    )
    assert leaf._decimal_or_none is ack_core._decimal_or_none
    assert leaf._decimal_text is ack_core._decimal_text
    assert leaf._ack_matcher_module is ack_matcher


def test_ack_matcher_decimal_retained():
    from decimal import Decimal

    assert ack_matcher.Decimal is Decimal


def test_facade_first_import_orders():
    for first in ("acks", "store"):
        code = (
            "import %s; import ack_matcher; "
            "import ack_matcher_factory; "
            "assert ack_matcher.warning_acknowledgement_matcher "
            "is ack_matcher_factory.warning_acknowledgement_matcher"
            % first
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr


def test_matcher_tally_attributes_start_clean():
    matcher = leaf.warning_acknowledgement_matcher([])
    assert matcher.excess == 0
    assert matcher.acknowledged_total == 0
    assert matcher.aggregate_cap is None
    assert matcher.ack_info == {}
    assert matcher("amount", "required", "a") is False
