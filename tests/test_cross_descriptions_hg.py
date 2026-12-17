"""Track HG: plain word descriptions in cross_descriptions."""

import subprocess
import sys

import cross_descriptions
import cross_rules
import cross_validation
import engine

MOVED = [
    "_band_words", "_describe_cross_rule", "_expected_group_words",
    "_filter_words", "_summary_groups", "describe_cross_rule",
]


def test_moved_names_identical():
    assert len(MOVED) == 6
    for name in MOVED:
        assert getattr(cross_validation, name) is getattr(
            cross_descriptions, name), name
        assert getattr(cross_rules, name) is getattr(
            cross_descriptions, name), name
        assert getattr(engine, name) is getattr(
            cross_descriptions, name), name


def test_leaf_imports_without_cross_validation():
    code = (
        "import sys; import cross_descriptions; "
        "assert 'cross_validation' not in sys.modules; "
        "assert 'cross_rules' not in sys.modules; "
        "assert 'engine' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_description_round_trip():
    rule = {"kind": "compare", "left": "a", "op": "lte",
            "right": "b", "severity": "warning"}
    assert cross_descriptions.describe_cross_rule(rule) == (
        "a at most b (warning)")
    assert engine.describe_cross_rule(rule) == "a at most b (warning)"
    band = {"kind": "row_count_band", "min_rows": 1, "max_rows": 10}
    assert "1" in cross_descriptions.describe_cross_rule(band)


def test_summary_groups_round_trip():
    run = {"violations": []}
    assert cross_descriptions._summary_groups(run) == (
        engine._summary_groups(run))
