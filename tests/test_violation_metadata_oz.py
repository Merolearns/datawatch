"""Track OZ pins: violation_metadata body in the leaf module.

The rebuild body moved from violation_counts into the
violation_metadata leaf, which receives the ViolationCounts class
as an injected factory. violation_counts.violation_metadata stays
the public entry point as a thin wrapper, so its identity,
__module__, and pickle home are unchanged, and violation_counts
remains the canonical patch point for counting behavior.
"""

import copy
import inspect
import pickle
import subprocess
import sys
from pathlib import Path

import pytest

import engine
import guard_metadata
import violation_counts
import violation_metadata as leaf

ROOT = Path(__file__).resolve().parent.parent


def _result():
    return {
        "violations": [
            {
                "row": 1, "column": "email", "rule": "required",
                "severity": "error", "message": "missing", "value": "x",
            },
            {
                "row": 2, "column": "age", "rule": "range",
                "severity": "warning", "message": "high", "value": "y",
            },
        ]
    }


def test_public_identity_and_module_home():
    assert violation_counts.violation_metadata is engine.violation_metadata
    assert violation_counts.violation_metadata.__module__ == (
        "violation_counts"
    )
    assert leaf.violation_metadata is not violation_counts.violation_metadata
    assert leaf.violation_metadata.__module__ == "violation_metadata"


def test_leaf_isolation_fresh_interpreter():
    code = (
        "import sys\n"
        "import violation_metadata\n"
        "assert 'violation_counts' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_pickle_paths_resolve_to_themselves():
    wrapper = pickle.loads(
        pickle.dumps(violation_counts.violation_metadata)
    )
    assert wrapper is violation_counts.violation_metadata
    leaf_fn = pickle.loads(pickle.dumps(leaf.violation_metadata))
    assert leaf_fn is leaf.violation_metadata


def test_round_trip_matches_leaf_direct_call():
    via_wrapper = violation_counts.violation_metadata(_result())
    via_leaf = leaf.violation_metadata(
        _result(), violation_counts.ViolationCounts
    )
    assert via_wrapper == via_leaf
    assert "violations" not in via_wrapper
    assert via_wrapper["violations_total"] == 2
    assert via_wrapper["bad_rows"] == [1]
    assert via_wrapper["warning_rows"] == [2]
    assert via_wrapper["violations_truncated"] is False


def test_stored_totals_and_summary_preserved():
    result = _result()
    result["violations_total"] = 7
    result["violations_truncated"] = True
    result["violations_summary"] = [{"column": "kept"}]
    result["bad_rows"] = [9]
    metadata = violation_counts.violation_metadata(result)
    assert metadata["violations_total"] == 7
    assert metadata["violations_truncated"] is True
    assert metadata["violations_summary"] == [{"column": "kept"}]
    assert metadata["bad_rows"] == [9]


def test_wrapper_passes_current_violation_counts(monkeypatch):
    def exploding_factory():
        raise RuntimeError("factory reached")

    monkeypatch.setattr(
        violation_counts, "ViolationCounts", exploding_factory
    )
    with pytest.raises(RuntimeError, match="factory reached"):
        violation_counts.violation_metadata(_result())


def test_leaf_patch_intercepts_wrapper(monkeypatch):
    monkeypatch.setattr(
        leaf, "violation_metadata",
        lambda result, counts_factory: {"sentinel": True},
    )
    assert violation_counts.violation_metadata(_result()) == {
        "sentinel": True
    }


def test_leaf_fails_closed_without_factory():
    with pytest.raises(TypeError):
        leaf.violation_metadata(_result())
    parameter = inspect.signature(leaf.violation_metadata).parameters[
        "counts_factory"
    ]
    assert parameter.default is inspect.Parameter.empty


def test_leaf_globals_and_absent_names():
    # The only collaborator the leaf resolves on its own is the
    # identical guard_metadata helper; the counting names are
    # absent here so patching them on the leaf cannot silently
    # do nothing.
    assert leaf.guard_reason_totals is guard_metadata.guard_reason_totals
    assert not hasattr(leaf, "ViolationCounts")
    assert not hasattr(leaf, "MAX_VIOLATIONS")


def test_wrapper_surface_and_factory_contract(monkeypatch):
    signature = inspect.signature(violation_counts.violation_metadata)
    assert list(signature.parameters) == ["result"]
    wrapper = violation_counts.violation_metadata
    assert wrapper.__name__ == "violation_metadata"
    assert wrapper.__qualname__ == "violation_metadata"
    calls = []
    real_counts = violation_counts.ViolationCounts

    def recording_factory():
        calls.append(())
        return real_counts()

    monkeypatch.setattr(
        violation_counts, "ViolationCounts", recording_factory
    )
    violation_counts.violation_metadata(_result())
    assert calls == [()]


def test_cap_patch_on_violation_counts_governs_counting(monkeypatch):
    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 2)
    counts = violation_counts.ViolationCounts()
    for index in range(4):
        counts.append(
            {
                "row": index, "column": "c", "rule": "r",
                "severity": "error", "message": "m", "value": "v",
            }
        )
    assert counts.total == 4
    assert len(counts.result()["violations"]) == 2


def test_falsy_stored_values_preserved_and_input_untouched():
    result = _result()
    result["violations_total"] = 0
    result["violations_summary"] = []
    result["bad_rows"] = []
    result["warning_rows"] = []
    snapshot = copy.deepcopy(result)
    metadata = violation_counts.violation_metadata(result)
    assert metadata["violations_total"] == 0
    assert metadata["violations_summary"] == []
    assert metadata["bad_rows"] == []
    assert metadata["warning_rows"] == []
    assert result == snapshot


def test_import_order_leaf_first_and_resident_first():
    code = (
        "import violation_metadata as leaf\n"
        "import violation_counts, engine\n"
        "assert engine.violation_metadata is "
        "violation_counts.violation_metadata\n"
        "assert leaf.violation_metadata is not "
        "violation_counts.violation_metadata\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
