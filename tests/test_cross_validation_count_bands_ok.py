"""Track OK pins: count-band validation leaf.

The row count band and group count band branches of
_validate_cross_rules moved verbatim from cross_validation
into cross_validation_count_bands. These pins hold the
identity chain, the leaf isolation, the pickle paths, the
exact error messages, and the dispatcher patch seam.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import cross_rules
import cross_validation
import parser_caps
from cross_validation_count_bands import (
    _validate_group_count_band,
    _validate_row_count_band,
)

MAX_ROWS = parser_caps.MAX_ROWS
ROOT = Path(__file__).resolve().parent.parent


def test_identity_across_modules():
    assert cross_validation._validate_row_count_band is _validate_row_count_band
    assert cross_validation._validate_group_count_band is _validate_group_count_band
    assert cross_validation._validate_cross_rules is cross_rules._validate_cross_rules
    assert _validate_row_count_band.__module__ == "cross_validation_count_bands"
    assert _validate_group_count_band.__module__ == "cross_validation_count_bands"


def test_leaf_isolation():
    code = (
        "import sys\n"
        "import cross_validation_count_bands\n"
        "assert 'cross_validation' not in sys.modules\n"
        "assert 'cross_rules' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_paths():
    blob = pickle.dumps(_validate_row_count_band)
    assert b"cross_validation_count_bands" in blob
    assert pickle.loads(blob) is _validate_row_count_band
    old = b"ccross_validation\n_validate_row_count_band\n."
    assert pickle.loads(old) is _validate_row_count_band
    old_group = b"ccross_validation\n_validate_group_count_band\n."
    assert pickle.loads(old_group) is _validate_group_count_band


def _whole(key, label):
    return (
        f"{label} rule {key} must be a whole "
        f"number from 0 to {MAX_ROWS:,}."
    )


def test_row_count_band_direct_round_trip():
    for rule in (
        {"min_rows": 1},
        {"max_rows": 5},
        {"min_rows": 2, "max_rows": 5},
        {"min_rows": 0, "max_rows": 3},
        {"min_rows": MAX_ROWS},
    ):
        assert _validate_row_count_band(rule) is None
    with pytest.raises(ValueError) as exc:
        _validate_row_count_band({})
    assert str(exc.value) == (
        "A row count rule needs a minimum, a maximum, or both."
    )
    with pytest.raises(ValueError) as exc:
        _validate_row_count_band({"min_rows": 0})
    assert str(exc.value) == (
        "A row count minimum of 0 checks nothing; give a "
        "real minimum or a maximum."
    )
    for rule, key in (
        ({"min_rows": True}, "min_rows"),
        ({"min_rows": 2.5}, "min_rows"),
        ({"max_rows": -1}, "max_rows"),
        ({"max_rows": MAX_ROWS + 1}, "max_rows"),
    ):
        with pytest.raises(ValueError) as exc:
            _validate_row_count_band(rule)
        assert str(exc.value) == _whole(key, "Row count")
    with pytest.raises(ValueError) as exc:
        _validate_row_count_band({"min_rows": 5, "max_rows": 3})
    assert str(exc.value) == "Row count rule minimum is above its maximum."


def test_group_count_band_direct_round_trip():
    for rule in (
        {"min_rows": 1},
        {"max_rows": 5},
        {"min_rows": 2, "max_rows": 5},
        {"min_rows": 0, "max_rows": 3},
        {"min_rows": MAX_ROWS},
    ):
        assert _validate_group_count_band(rule) is None
    with pytest.raises(ValueError) as exc:
        _validate_group_count_band({})
    assert str(exc.value) == (
        "A group count rule needs a minimum, a maximum, or both."
    )
    with pytest.raises(ValueError) as exc:
        _validate_group_count_band({"min_rows": 0})
    assert str(exc.value) == (
        "A group count minimum of 0 checks nothing; "
        "give a real minimum or a maximum."
    )
    for rule, key in (
        ({"min_rows": True}, "min_rows"),
        ({"min_rows": 2.5}, "min_rows"),
        ({"max_rows": -1}, "max_rows"),
        ({"max_rows": MAX_ROWS + 1}, "max_rows"),
    ):
        with pytest.raises(ValueError) as exc:
            _validate_group_count_band(rule)
        assert str(exc.value) == _whole(key, "Group count")
    with pytest.raises(ValueError) as exc:
        _validate_group_count_band({"min_rows": 5, "max_rows": 3})
    assert str(exc.value) == "Group count rule minimum is above its maximum."


def test_dispatcher_round_trip():
    columns = [{"name": "region", "type": "string"}]
    contract = {"cross_rules": [
        {"kind": "row_count_band", "min_rows": 2, "max_rows": 4},
        {"kind": "group_count_band", "group_by": "region", "min_rows": 1},
    ]}
    assert cross_validation._validate_cross_rules(contract, columns) is None
    bad_row = {"cross_rules": [{"kind": "row_count_band", "min_rows": 0}]}
    with pytest.raises(ValueError) as exc:
        cross_validation._validate_cross_rules(bad_row, columns)
    assert str(exc.value) == (
        "A row count minimum of 0 checks nothing; give a "
        "real minimum or a maximum."
    )
    bad_group = {"cross_rules": [
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 5, "max_rows": 3},
    ]}
    with pytest.raises(ValueError) as exc:
        cross_validation._validate_cross_rules(bad_group, columns)
    assert str(exc.value) == "Group count rule minimum is above its maximum."


def test_cap_mutation_governs_both_paths(monkeypatch):
    monkeypatch.setattr(parser_caps, "MAX_ROWS", 10)
    with pytest.raises(ValueError) as exc:
        _validate_row_count_band({"min_rows": 11})
    assert str(exc.value) == (
        "Row count rule min_rows must be a whole "
        "number from 0 to 10."
    )
    contract = {"cross_rules": [
        {"kind": "group_count_band", "group_by": "region",
         "max_rows": 11},
    ]}
    columns = [{"name": "region", "type": "string"}]
    with pytest.raises(ValueError) as exc:
        cross_validation._validate_cross_rules(contract, columns)
    assert str(exc.value) == (
        "Group count rule max_rows must be a whole "
        "number from 0 to 10."
    )
    assert _validate_row_count_band({"min_rows": 10}) is None


def test_dispatcher_valid_variants_and_first_error_order():
    columns = [{"name": "region", "type": "string"}]
    valid = {"cross_rules": [
        {"kind": "row_count_band", "min_rows": 1},
        {"kind": "row_count_band", "max_rows": 9},
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 4},
        {"kind": "group_count_band", "group_by": "region",
         "max_rows": 4},
    ]}
    assert cross_validation._validate_cross_rules(valid, columns) is None
    bad_row = {"kind": "row_count_band", "min_rows": 0}
    bad_group = {"kind": "group_count_band", "group_by": "region",
                 "min_rows": 5, "max_rows": 3}
    with pytest.raises(ValueError) as exc:
        cross_validation._validate_cross_rules(
            {"cross_rules": [bad_row, bad_group]}, columns
        )
    assert str(exc.value).startswith("A row count minimum of 0")
    with pytest.raises(ValueError) as exc:
        cross_validation._validate_cross_rules(
            {"cross_rules": [bad_group, bad_row]}, columns
        )
    assert str(exc.value).startswith("Group count rule minimum")


def test_dispatcher_patch_seam(monkeypatch):
    calls = []
    monkeypatch.setattr(
        cross_validation, "_validate_row_count_band", calls.append
    )
    contract = {"cross_rules": [{"kind": "row_count_band", "min_rows": 1}]}
    cross_validation._validate_cross_rules(contract, [])
    assert calls == [{"kind": "row_count_band", "min_rows": 1}]
