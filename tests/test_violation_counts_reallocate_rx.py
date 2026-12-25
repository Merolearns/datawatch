"""Track RX pins: acknowledgement reallocation lives in the leaf.

The reallocate_acknowledged body moved from violation_counts into
violation_counts_reallocate. The class method on ViolationCounts is
a thin delegate that passes the instance to the leaf through its
module object at call time, so the method keeps violation_counts as
its __module__ and pickle home, patching the leaf function
intercepts the method, and the leaf reads no module-level state
(in particular not MAX_VIOLATIONS), so the documented cap patching
asymmetry is unchanged.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import engine
import violation_counts
import violation_counts_reallocate as leaf

ROOT = Path(__file__).resolve().parent.parent


def _warning(row, group="g", group_by="gb"):
    return {
        "row": row,
        "column": "c",
        "rule": "r",
        "severity": "warning",
        "value": "v",
        "message": "m",
        "group": group,
        "group_by": group_by,
    }


def _counts_with_two_acknowledged():
    counts = violation_counts.ViolationCounts(acknowledged=lambda *a: True)
    first = _warning(1)
    second = _warning(2)
    counts.append(first)
    counts.append(second)
    return counts, first, second


def test_method_home_and_leaf_wiring():
    method = violation_counts.ViolationCounts.reallocate_acknowledged
    assert method.__module__ == "violation_counts"
    assert leaf.reallocate_acknowledged.__module__ == (
        "violation_counts_reallocate"
    )
    assert violation_counts._violation_counts_reallocate_leaf is leaf


def test_engine_class_identity():
    assert engine.ViolationCounts is violation_counts.ViolationCounts
    assert (
        engine.ViolationCounts.reallocate_acknowledged
        is violation_counts.ViolationCounts.reallocate_acknowledged
    )


def test_leaf_imports_without_violation_counts():
    code = (
        "import sys\n"
        "import violation_counts_reallocate\n"
        "assert 'violation_counts' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT)


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf.reallocate_acknowledged)
    assert pickle.loads(blob) is leaf.reallocate_acknowledged


def test_method_pickle_home_is_violation_counts():
    method = violation_counts.ViolationCounts.reallocate_acknowledged
    assert pickle.loads(pickle.dumps(method)) is method


def test_demote_round_trip():
    counts, first, second = _counts_with_two_acknowledged()
    assert counts.warnings == 0
    assert counts.acknowledged_warnings == 2
    counts.reallocate_acknowledged([("c", "r", "g", "gb", 1)], [])
    assert counts.total == 2
    assert counts.warnings == 1
    assert counts.acknowledged_warnings == 1
    assert counts.warning_row_counts[1] == 1
    assert counts.acknowledged_row_counts[1] == 0
    assert counts.acknowledged_row_counts[2] == 1
    assert counts.groups[("c", "r", "warning", False, "g", "gb")] == 1
    assert counts.groups[("c", "r", "warning", True, "g", "gb")] == 1
    assert "acknowledged" not in first
    assert second.get("acknowledged") is True
    result = counts.result()
    assert result["warning_rows"] == [1]
    assert result["acknowledged_warning_rows"] == [2]
    summary = {(s["severity"], bool(s.get("acknowledged"))): s["count"]
               for s in result["violations_summary"]}
    assert summary == {("warning", False): 1, ("warning", True): 1}


def test_demote_then_promote_restores_counters():
    counts, first, second = _counts_with_two_acknowledged()
    key = ("c", "r", "g", "gb", 1)
    counts.reallocate_acknowledged([key], [])
    counts.reallocate_acknowledged([], [key])
    assert counts.warnings == 0
    assert counts.acknowledged_warnings == 2
    assert counts.warning_row_counts[1] == 0
    assert counts.acknowledged_row_counts[1] == 1
    assert counts.groups[("c", "r", "warning", True, "g", "gb")] == 2
    assert second.get("acknowledged") is True


def test_promote_flags_warning_bucket_entry():
    counts = violation_counts.ViolationCounts(
        acknowledged=lambda *a: a[2] == "ack"
    )
    acked = _warning(1)
    acked["value"] = "ack"
    plain = _warning(2)
    plain["value"] = "plain"
    counts.append(acked)
    counts.append(plain)
    assert counts.warnings == 1
    assert counts.acknowledged_warnings == 1
    counts.reallocate_acknowledged([], [("c", "r", "g", "gb", 2)])
    assert counts.warnings == 0
    assert counts.acknowledged_warnings == 2
    assert counts.acknowledged_row_counts[2] == 1
    assert plain.get("acknowledged") is True
    assert acked.get("acknowledged") is True


def test_reallocate_without_group():
    counts = violation_counts.ViolationCounts(acknowledged=lambda *a: True)
    lone = _warning(7, group=None, group_by=None)
    counts.append(lone)
    counts.reallocate_acknowledged([("c", "r", None, None, 7)], [])
    assert counts.warnings == 1
    assert counts.acknowledged_warnings == 0
    assert "acknowledged" not in lone


def test_patch_leaf_intercepts_method(monkeypatch):
    seen = {}

    def fake(counts, demoted, promoted):
        seen["args"] = (counts, demoted, promoted)
        return "patched"

    monkeypatch.setattr(leaf, "reallocate_acknowledged", fake)
    counts = violation_counts.ViolationCounts()
    outcome = counts.reallocate_acknowledged(["d"], ["p"])
    assert outcome == "patched"
    assert seen["args"] == (counts, ["d"], ["p"])


def test_reallocate_ignores_max_violations_cap(monkeypatch):
    counts, first, second = _counts_with_two_acknowledged()
    monkeypatch.setattr(violation_counts, "MAX_VIOLATIONS", 1)
    counts.reallocate_acknowledged([("c", "r", "g", "gb", 1)], [])
    assert counts.warnings == 1
    assert counts.acknowledged_warnings == 1
    assert "acknowledged" not in first
    assert second.get("acknowledged") is True
    assert len(counts._retained_acknowledged) == 2
