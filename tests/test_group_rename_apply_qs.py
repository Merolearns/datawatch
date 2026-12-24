"""Track QS pins: apply_group_rename lives in group_rename_apply.

group_rename_review re-exports the name identically; the leaf is
import-isolated and the rename application round trips behave
exactly as before the split.
"""

import pickle
import subprocess
import sys

import group_rename_apply
import group_rename_review


def test_reexport_identity():
    assert (
        group_rename_review.apply_group_rename
        is group_rename_apply.apply_group_rename
    )


def test_leaf_import_isolated():
    code = (
        "import group_rename_apply, sys;"
        "assert 'group_rename_review' not in sys.modules;"
        "assert 'group_rename' not in sys.modules;"
        "assert 'store' not in sys.modules;"
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    func = pickle.loads(pickle.dumps(group_rename_apply.apply_group_rename))
    assert func is group_rename_apply.apply_group_rename


def _named_contract():
    return {"expected_lists": {"regions": ["north", "south"]}}


def test_named_list_replace_round_trip():
    contract = _named_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, "regions", None, "north", "northeast", False
    )
    assert error is None
    assert count == 2
    assert contract["expected_lists"]["regions"] == [
        "northeast", "south",
    ]


def test_named_list_transition_keeps_both():
    contract = _named_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, "regions", None, "north", "northeast", True
    )
    assert error is None
    assert count == 3
    assert contract["expected_lists"]["regions"] == [
        "north", "south", "northeast",
    ]


def test_named_list_errors_leave_contract_untouched():
    contract = _named_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, "missing", None, "north", "northeast", False
    )
    assert count is None
    assert error == "That expected list has changed."
    count, error = group_rename_apply.apply_group_rename(
        contract, "regions", None, "east", "northeast", False
    )
    assert count is None
    assert error == "That expected list has changed."
    count, error = group_rename_apply.apply_group_rename(
        contract, "regions", None, "north", "south", False
    )
    assert count is None
    assert error == "That group is already in the list."
    assert contract == _named_contract()


def _rule_contract():
    return {
        "cross_rules": [
            {"expected_groups": ["alpha", "beta"]},
            {"expected_groups": ["gamma"]},
        ]
    }


def test_rule_replace_round_trip():
    contract = _rule_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, None, 1, "gamma", "delta", False
    )
    assert error is None
    assert count == 1
    assert contract["cross_rules"][1]["expected_groups"] == ["delta"]
    assert contract["cross_rules"][0]["expected_groups"] == [
        "alpha", "beta",
    ]


def test_rule_transition_keeps_both():
    contract = _rule_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, None, 0, "alpha", "aleph", True
    )
    assert error is None
    assert count == 3
    assert contract["cross_rules"][0]["expected_groups"] == [
        "alpha", "beta", "aleph",
    ]


def test_rule_errors_leave_contract_untouched():
    contract = _rule_contract()
    count, error = group_rename_apply.apply_group_rename(
        contract, None, 5, "alpha", "aleph", False
    )
    assert count is None
    assert error == "That rule has changed."
    count, error = group_rename_apply.apply_group_rename(
        contract, None, -1, "alpha", "aleph", False
    )
    assert count is None
    assert error == "That rule has changed."
    count, error = group_rename_apply.apply_group_rename(
        contract, None, 0, "omega", "aleph", False
    )
    assert count is None
    assert error == "That expected list has changed."
    count, error = group_rename_apply.apply_group_rename(
        contract, None, 0, "alpha", "beta", False
    )
    assert count is None
    assert error == "That group is already in the list."
    assert contract == _rule_contract()
