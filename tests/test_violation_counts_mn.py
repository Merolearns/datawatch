"""Track MN pins: violation counting lives in violation_counts.py.

engine re-exports ViolationCounts, violation_metadata, and
MAX_VIOLATIONS as the identical objects, the leaf never imports
engine, and the retention cap is patched on the leaf, where the
counting internals read it.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import engine
import violation_counts

ROOT = Path(__file__).resolve().parent.parent


def test_moved_names_identical_across_leaf_and_engine():
    assert violation_counts.ViolationCounts is engine.ViolationCounts
    assert violation_counts.violation_metadata is engine.violation_metadata
    assert violation_counts.MAX_VIOLATIONS == engine.MAX_VIOLATIONS == 5_000
    assert violation_counts.violation_metadata.__module__ == (
        "violation_counts"
    )
    assert violation_counts.ViolationCounts.__module__ == "violation_counts"


def test_leaf_imports_without_engine():
    code = (
        "import sys\n"
        "import violation_counts\n"
        "assert 'engine' not in sys.modules, 'leaf pulled in engine'\n"
        "print('isolated')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "isolated" in proc.stdout


def _violation(row, column, rule, severity=None, value="x"):
    v = {"row": row, "column": column, "rule": rule, "value": value,
         "message": "m"}
    if severity is not None:
        v["severity"] = severity
    return v


def test_counts_round_trip_errors_warnings_and_default_severity():
    counts = violation_counts.ViolationCounts()
    counts.append(_violation(1, "status", "allowed"))  # severity defaults
    counts.append(_violation(2, "status", "allowed", "error"))
    counts.append(_violation(3, "channel", "allowed", "warning"))
    counts.append(_violation(3, "channel", "allowed", "warning"))
    result = counts.result()
    assert result["violations_total"] == 4
    assert result["violations_truncated"] is False
    assert result["bad_rows"] == [1, 2]
    assert result["warning_rows"] == [3]
    assert result["acknowledged_warning_rows"] == []
    assert len(result["violations"]) == 4
    assert result["violations"][0]["severity"] == "error"
    summary = {
        (s["column"], s["rule"], s["severity"]): s["count"]
        for s in result["violations_summary"]
    }
    assert summary == {
        ("status", "allowed", "error"): 2,
        ("channel", "allowed", "warning"): 2,
    }


def test_counts_cap_reads_leaf_global(monkeypatch):
    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 2)
    counts = violation_counts.ViolationCounts()
    for row in (1, 2, 3):
        counts.append(_violation(row, "status", "allowed", "error"))
    result = counts.result()
    assert result["violations_total"] == 3
    assert len(result["violations"]) == 2
    assert result["violations_truncated"] is True
    assert result["bad_rows"] == [1, 2, 3]


def test_violation_metadata_round_trip():
    counts = violation_counts.ViolationCounts()
    counts.append(_violation(1, "status", "allowed", "error"))
    counts.append(_violation(2, "channel", "allowed", "warning"))
    result = counts.result()
    result["cross_skipped"] = 7
    metadata = violation_counts.violation_metadata(result)
    assert "violations" not in metadata
    assert metadata["violations_total"] == 2
    assert metadata["violations_truncated"] is False
    assert metadata["bad_rows"] == [1]
    assert metadata["warning_rows"] == [2]
    assert metadata["cross_skipped"] == 7
    assert metadata["cross_filtered"] == 0
    # Pre-migration fallback: no stored totals, totals are recomputed
    # and truncation is reported as False.
    legacy = {"violations": result["violations"]}
    legacy_meta = violation_counts.violation_metadata(legacy)
    assert legacy_meta["violations_total"] == 2
    assert legacy_meta["violations_truncated"] is False


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(
        violation_counts.violation_metadata
    )) is violation_counts.violation_metadata
    assert pickle.loads(pickle.dumps(
        violation_counts.ViolationCounts
    )) is violation_counts.ViolationCounts
