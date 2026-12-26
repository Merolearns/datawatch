"""Track TG pins: the group_count_band branch lives in
cross_group_count_band.py, re-exported by cross_group, with the
failure helpers resolved through the cross_group module object
at call time.
"""

import pickle
import subprocess
import sys
from pathlib import Path

import cross_group
import cross_group_count_band

ROOT = Path(__file__).resolve().parent.parent

COLS = {"region": {"type": "string"}, "amount": {"type": "number"}}
HDRS = {"region": "Region", "amount": "Amount"}


def _rows(*pairs):
    return [{"Region": r, "Amount": a} for r, a in pairs]


def _run(rule, rows, severity="error"):
    violations = []
    result = cross_group._evaluate_group_rule(
        rule, rows, COLS, HDRS, violations, severity
    )
    return result, violations


def test_tg_reexport_identity():
    assert (
        cross_group._evaluate_group_count_band
        is cross_group_count_band._evaluate_group_count_band
    )


def test_tg_module_home():
    assert (
        cross_group_count_band._evaluate_group_count_band.__module__
        == "cross_group_count_band"
    )
    assert cross_group._evaluate_group_rule.__module__ == "cross_group"


def test_tg_facade_chain_identity():
    import cross_aggregate
    import cross_rules

    assert (
        cross_aggregate._evaluate_group_rule
        is cross_group._evaluate_group_rule
    )
    assert (
        cross_rules._evaluate_group_rule
        is cross_group._evaluate_group_rule
    )


def test_tg_leaf_first_import_order():
    code = (
        "import sys\n"
        "import cross_group_count_band\n"
        "assert 'cross_group' in sys.modules\n"
        "assert 'cross_aggregate' not in sys.modules\n"
        "assert 'cross_rules' not in sys.modules\n"
        "assert 'engine' not in sys.modules\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_tg_resident_first_import_order():
    code = (
        "import cross_group\n"
        "import cross_group_count_band\n"
        "assert (cross_group._evaluate_group_count_band is "
        "cross_group_count_band._evaluate_group_count_band)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_tg_pickle_by_leaf_path():
    fn = cross_group_count_band._evaluate_group_count_band
    assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_tg_within_band_round_trip():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 3},
        _rows(("North", "1"), ("North", "2"), ("South", "3")),
    )
    assert result == (2, 0, 0)
    assert violations == []


def test_tg_below_min_singular_wording():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 2, "max_rows": None},
        _rows(("North", "1"), ("South", "1"), ("South", "2")),
    )
    assert result == (2, 0, 0)
    assert len(violations) == 1
    assert violations[0]["message"] == (
        "region 'North' has 1 row, below the expected minimum "
        "of 2 rows per group"
    )
    assert violations[0]["value"] == "1"
    assert violations[0]["group"] == "North"


def test_tg_below_min_plural_and_above_max():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 4, "max_rows": None},
        _rows(("North", "1"), ("North", "2")),
    )
    assert result == (1, 0, 0)
    assert violations[0]["message"] == (
        "region 'North' has 2 rows, below the expected minimum "
        "of 4 rows per group"
    )
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": None, "max_rows": 1},
        _rows(("North", "1"), ("North", "2"), ("South", "1")),
    )
    assert result == (2, 0, 0)
    assert violations[0]["message"] == (
        "region 'North' has 2 rows, above the expected maximum "
        "of 1 rows per group"
    )


def test_tg_expected_group_missing():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 5,
         "expected_groups": ["North", "South", "East"]},
        _rows(("North", "1"), ("South", "1")),
    )
    assert result == (5, 0, 0)
    assert len(violations) == 1
    assert violations[0]["message"] == (
        "region 'East' is expected in every delivery but no "
        "rows for it were counted in this file"
    )


def test_tg_strict_unlisted():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 5,
         "expected_groups": ["North"], "strict_groups": True},
        _rows(("North", "1"), ("West", "1")),
    )
    assert result == (4, 0, 0)
    assert violations[0]["message"] == (
        "region 'West' arrived but is not in the expected "
        "group list"
    )


def test_tg_ungroupable_skipped():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 5},
        _rows(("North", "1"), ("", "1"), ("South", "1")),
    )
    assert result == (2, 1, 0)
    assert violations == []


def test_tg_warning_severity():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 3, "max_rows": None},
        _rows(("North", "1")),
        severity="warning",
    )
    assert result == (1, 0, 0)
    assert violations[0]["severity"] == "warning"


def test_tg_filtered_accounting():
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 2, "max_rows": None,
         "filter_column": "amount", "filter_values": ["1"]},
        _rows(("North", "1"), ("North", "2"), ("South", "1")),
    )
    assert result == (2, 0, 1)
    assert [v["group"] for v in violations] == ["North", "South"]


def test_tg_cross_group_patch_governs_leaf(monkeypatch):
    calls = []

    def fake_expected(rule, present, filtered, matched,
                      ungroupable=0):
        calls.append(("expected", matched, ungroupable))
        return [], 0

    def fake_report(failures, violations, kind, severity,
                    group_by=None):
        calls.append(("report", list(failures), kind, group_by))

    monkeypatch.setattr(
        cross_group, "_expected_group_failures", fake_expected
    )
    monkeypatch.setattr(
        cross_group, "_report_group_failures", fake_report
    )
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 5, "max_rows": None,
         "expected_groups": ["North"]},
        _rows(("North", "1"), ("South", "1")),
    )
    # The leaf read both helpers through the cross_group module
    # object: the fakes saw the band call, and the real reporting
    # never ran, so violations stays empty despite the failures.
    assert calls[0] == ("expected", 2, 0)
    assert calls[1][0] == "report"
    assert len(calls[1][1]) == 2
    assert violations == []
    assert result == (2, 0, 0)


def test_tg_leaf_patch_does_not_rebind_resident(monkeypatch):
    original = cross_group_count_band._evaluate_group_count_band
    monkeypatch.setattr(
        cross_group_count_band, "_evaluate_group_count_band",
        lambda *a, **k: 0,
    )
    assert cross_group._evaluate_group_count_band is original


def test_tg_resident_patch_governs_evaluator(monkeypatch):
    calls = []

    def stub(rule, groups, filtered, row_count, ungroupable,
             violations, severity):
        calls.append((rule["kind"], row_count, severity))
        return 99

    monkeypatch.setattr(
        cross_group, "_evaluate_group_count_band", stub
    )
    result, violations = _run(
        {"kind": "group_count_band", "group_by": "region",
         "min_rows": 1, "max_rows": 3},
        _rows(("North", "1")),
    )
    # The resident resolves its own import binding at call time,
    # so the cross_group patch intercepts the band branch and its
    # return value flows through the resident's tuple unchanged.
    assert calls == [("group_count_band", 1, "error")]
    assert result == (99, 0, 0)
    assert violations == []


def test_tg_fresh_process_default_protocol_unpickle():
    import binascii

    payload = binascii.hexlify(
        pickle.dumps(
            cross_group_count_band._evaluate_group_count_band
        )
    ).decode("ascii")
    code = (
        "import binascii, pickle, sys\n"
        "fn = pickle.loads(binascii.unhexlify(sys.argv[1]))\n"
        "import cross_group_count_band\n"
        "assert fn is "
        "cross_group_count_band._evaluate_group_count_band\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, payload],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_tg_reload_consistency():
    code = (
        "import importlib\n"
        "import cross_group\n"
        "import cross_group_count_band as leaf\n"
        "importlib.reload(cross_group)\n"
        "assert (cross_group._evaluate_group_count_band is "
        "leaf._evaluate_group_count_band)\n"
        "seen = []\n"
        "cross_group._report_group_failures = (\n"
        "    lambda failures, violations, kind, severity, "
        "group_by=None: seen.extend(failures))\n"
        "violations = []\n"
        "result = cross_group._evaluate_group_rule(\n"
        "    {'kind': 'group_count_band', 'group_by': 'region',"
        " 'min_rows': 3, 'max_rows': None},\n"
        "    [{'Region': 'North', 'Amount': '1'}],\n"
        "    {'region': {'type': 'string'},"
        " 'amount': {'type': 'number'}},\n"
        "    {'region': 'Region', 'amount': 'Amount'},\n"
        "    violations, 'error')\n"
        "assert result == (1, 0, 0), result\n"
        "assert len(seen) == 1, seen\n"
        "assert violations == []\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_tg_sum_kind_unaffected():
    result, violations = _run(
        {"kind": "group_sum_equals", "group_by": "region",
         "column": "amount", "expected": "10"},
        _rows(("North", "4"), ("North", "6"), ("South", "3")),
    )
    assert result == (2, 0, 0)
    assert len(violations) == 1
    assert violations[0]["message"] == (
        "amount sums to 3 within region 'South', expected 10: "
        "7 less than expected"
    )
