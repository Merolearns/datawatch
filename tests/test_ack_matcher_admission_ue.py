"""Track UE pins: candidate admission gate in ack_matcher_admission.

The gate (rule fingerprint check, value check, matched
count) moved out of the matches closure in
ack_matcher_factory into the leaf ack_matcher_admission as
_admit_entry. The closure resolves it through the
ack_matcher module object at call time, so patching
ack_matcher._admit_entry intercepts admission for factory
matchers and patching the leaf name does not. The gate
loads no module globals, so the factory code tree's
pinned global set is unchanged.
"""

import dis
import pickle
import subprocess
import sys
from pathlib import Path

import ack_matcher
import ack_matcher_admission
import ack_matcher_factory

REPO_ROOT = Path(__file__).resolve().parent.parent


def _entry(**overrides):
    entry = {
        "rule_fingerprint": None,
        "value": None,
        "matched": 0,
    }
    entry.update(overrides)
    return entry


def _ack(**overrides):
    ack = {
        "id": 1,
        "column_name": "amount",
        "rule": "sum_equals",
        "value": None,
        "group_value": None,
        "rule_fingerprint": None,
        "ceiling": None,
        "observed_count": None,
        "deviation_bound": None,
        "observed_deviation": None,
        "deviation_bounds_by_group": None,
        "materiality_percent": None,
        "provisional": 0,
        "last_refill_at": "",
        "created_at": "2026-01-01",
    }
    ack.update(overrides)
    return ack


def test_leaf_binds_through_ack_matcher():
    assert (
        ack_matcher._admit_entry
        is ack_matcher_admission._admit_entry
    )


def test_module_home_is_leaf():
    assert (
        ack_matcher_admission._admit_entry.__module__
        == "ack_matcher_admission"
    )


def test_leaf_import_loads_no_matcher_modules():
    code = (
        "import sys\n"
        "import ack_matcher_admission\n"
        "assert 'ack_matcher' not in sys.modules\n"
        "assert 'ack_matcher_factory' not in sys.modules\n"
        "print('isolated')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated" in result.stdout


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(
        ack_matcher_admission._admit_entry, protocol=2
    )
    assert pickle.loads(blob) is ack_matcher_admission._admit_entry


def test_admits_value_free_and_fingerprint_free():
    entry = _entry()
    assert ack_matcher_admission._admit_entry(entry, "fp9", "v") is True
    assert entry["matched"] == 1


def test_admits_exact_value_and_fingerprint():
    entry = _entry(rule_fingerprint="fp1", value="10")
    assert ack_matcher_admission._admit_entry(entry, "fp1", "10") is True
    assert entry["matched"] == 1


def test_skips_fingerprint_mismatch_without_counting():
    entry = _entry(rule_fingerprint="fp1")
    assert ack_matcher_admission._admit_entry(entry, "fp2", "10") is False
    assert entry["matched"] == 0


def test_skips_missing_fingerprint_without_counting():
    entry = _entry(rule_fingerprint="fp1")
    assert ack_matcher_admission._admit_entry(entry, None, "10") is False
    assert entry["matched"] == 0


def test_skips_value_mismatch_without_counting():
    entry = _entry(value="10")
    assert ack_matcher_admission._admit_entry(entry, None, "11") is False
    assert entry["matched"] == 0


def test_matcher_round_trip_value_gate():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(value="a", ceiling=5, observed_count=1)]
    )
    assert matcher("amount", "sum_equals", "b") is False
    assert matcher.ack_info[1]["matched"] == 0
    assert matcher("amount", "sum_equals", "a") is True
    assert matcher.ack_info[1]["matched"] == 1


def test_matcher_round_trip_fingerprint_gate():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(rule_fingerprint="fp1", ceiling=5, observed_count=1)]
    )
    assert matcher(
        "amount", "sum_equals", "x", rule_fingerprint="fp2"
    ) is False
    assert matcher.ack_info[1]["matched"] == 0
    assert matcher(
        "amount", "sum_equals", "x", rule_fingerprint="fp1"
    ) is True
    assert matcher.ack_info[1]["matched"] == 1


def test_patch_on_ack_matcher_intercepts_admission():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(value="a", ceiling=5, observed_count=1)]
    )
    original = ack_matcher._admit_entry
    ack_matcher._admit_entry = lambda entry, fp, value: False
    try:
        assert matcher("amount", "sum_equals", "a") is False
        assert matcher.ack_info[1]["matched"] == 0
    finally:
        ack_matcher._admit_entry = original
    assert matcher("amount", "sum_equals", "a") is True


def test_patch_on_leaf_does_not_intercept_admission():
    matcher = ack_matcher_factory.warning_acknowledgement_matcher(
        [_ack(value="a", ceiling=5, observed_count=1)]
    )
    original = ack_matcher_admission._admit_entry
    ack_matcher_admission._admit_entry = (
        lambda entry, fp, value: False
    )
    try:
        assert matcher("amount", "sum_equals", "a") is True
        assert matcher.ack_info[1]["matched"] == 1
    finally:
        ack_matcher_admission._admit_entry = original


def test_factory_global_set_keeps_legacy_loaders():
    names = set()

    def walk(code):
        for instruction in dis.get_instructions(code):
            if instruction.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                names.add(instruction.argval)
        for const in code.co_consts:
            if hasattr(const, "co_code"):
                walk(const)

    walk(
        ack_matcher_factory
        .warning_acknowledgement_matcher.__code__
    )
    assert {"Decimal", "abs", "_decimal_or_none", "_ack_entry"} <= names
