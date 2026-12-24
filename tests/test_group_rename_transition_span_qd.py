"""Track QD pins: transition span validation leaf.

The span checks and their caps moved from group_rename_review
into group_rename_transition_span; group_rename_review re-exports
the constants and the validator, and group_rename and store
re-export the constants onward. These pins hold the identity
chain, the leaf isolation, the pickle path, and the exact
validation behavior including through accept_group_rename.
"""

import pickle
import subprocess
import sys

import group_rename
import group_rename_review
import group_rename_transition_span as leaf
import store


def test_constants_identity_chain():
    assert leaf.MAX_RENAME_TRANSITION_DELIVERIES == 100
    assert leaf.MAX_RENAME_TRANSITION_DAYS == 365
    assert (
        group_rename_review.MAX_RENAME_TRANSITION_DELIVERIES
        is leaf.MAX_RENAME_TRANSITION_DELIVERIES
    )
    assert (
        group_rename_review.MAX_RENAME_TRANSITION_DAYS
        is leaf.MAX_RENAME_TRANSITION_DAYS
    )
    assert (
        group_rename.MAX_RENAME_TRANSITION_DELIVERIES
        is leaf.MAX_RENAME_TRANSITION_DELIVERIES
    )
    assert (
        group_rename.MAX_RENAME_TRANSITION_DAYS
        is leaf.MAX_RENAME_TRANSITION_DAYS
    )
    assert (
        store.MAX_RENAME_TRANSITION_DELIVERIES
        is leaf.MAX_RENAME_TRANSITION_DELIVERIES
    )
    assert (
        store.MAX_RENAME_TRANSITION_DAYS
        is leaf.MAX_RENAME_TRANSITION_DAYS
    )


def test_validator_identity_chain():
    assert (
        group_rename_review.validate_transition_span
        is leaf.validate_transition_span
    )
    assert (
        group_rename_review.accept_group_rename.__module__
        == "group_rename_review"
    )


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import group_rename_transition_span, sys;"
        "assert 'group_rename_review' not in sys.modules;"
        "assert 'group_rename' not in sys.modules;"
        "assert 'store' not in sys.modules;"
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_pickle_round_trip():
    func = pickle.loads(pickle.dumps(leaf.validate_transition_span))
    assert func is leaf.validate_transition_span
    old_path = pickle.loads(
        b"cgroup_rename_review\nvalidate_transition_span\n."
    )
    assert old_path is leaf.validate_transition_span


def test_validate_accepts_no_span_and_valid_spans():
    assert leaf.validate_transition_span(None, None) is None
    assert leaf.validate_transition_span(1, None) is None
    assert leaf.validate_transition_span(100, None) is None
    assert leaf.validate_transition_span(None, 1) is None
    assert leaf.validate_transition_span(None, 365) is None


def test_validate_rejects_both_spans():
    assert leaf.validate_transition_span(5, 5) == (
        "Pick one transition span: a number of deliveries or "
        "a number of days, not both."
    )


def test_validate_rejects_bad_deliveries():
    for bad in (0, 101, -1, True, 2.5, "3"):
        assert leaf.validate_transition_span(bad, None) == (
            "A rename transition lasts 1 to 100 deliveries."
        ), bad


def test_validate_rejects_bad_days():
    for bad in (0, 366, -1, False, 1.5, "7"):
        assert leaf.validate_transition_span(None, bad) == (
            "A rename transition lasts 1 to 365 days."
        ), bad


def test_accept_group_rename_uses_leaf_validator(tmp_path):
    # Span validation runs before any database access, so a
    # path that is never opened proves the wiring and wording.
    db = str(tmp_path / "never-opened.db")
    version, error = group_rename_review.accept_group_rename(
        db, 1, 1, list_name="x", rule_index=None,
        expected="a", arrived="b",
        transition_deliveries=3, transition_days=3,
    )
    assert version is None
    assert error == (
        "Pick one transition span: a number of deliveries or "
        "a number of days, not both."
    )
    version, error = group_rename_review.accept_group_rename(
        db, 1, 1, list_name="x", rule_index=None,
        expected="a", arrived="b", transition_deliveries=0,
    )
    assert version is None
    assert error == "A rename transition lasts 1 to 100 deliveries."
    version, error = group_rename_review.accept_group_rename(
        db, 1, 1, list_name="x", rule_index=None,
        expected="a", arrived="b", transition_days=366,
    )
    assert version is None
    assert error == "A rename transition lasts 1 to 365 days."
    assert not (tmp_path / "never-opened.db").exists()
