"""Track GV pins: guard disclosure and truncation from engine."""

import subprocess
import sys
from types import SimpleNamespace

import engine
import guard_metadata

MOVED = [
    "GUARD_REASON_LABELS", "GUARD_REASON_ORDER", "_excess_detail",
    "guard_disclosure", "guard_reason_totals", "truncation_notice",
]


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(engine, name) is getattr(guard_metadata, name)
    assert engine.GUARD_REASON_ORDER == (
        "ceiling", "deviation", "aggregate_cap",
        "aggregate_deviation_cap",
    )


def test_leaf_imports_without_engine():
    code = (
        "import sys; import guard_metadata; "
        "assert 'engine' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_guard_totals_and_disclosure_round_trip():
    detail = [
        {"reasons": {"ceiling": 2},
         "guard_reasons": {"ceiling": 2, "deviation": 1}},
        {"reasons": {"deviation": 1},
         "guard_reasons": {"deviation": 1}},
    ]
    precedence, guards = engine.guard_reason_totals(detail)
    assert precedence == {"ceiling": 2, "deviation": 1}
    assert guards == {"ceiling": 2, "deviation": 2}
    sentence = engine.guard_disclosure(detail)
    assert "3 excess warnings" in sentence
    assert "2 past the ceiling" in sentence
    assert engine.guard_disclosure([]) is None
    assert engine.guard_reason_totals(None) == ({}, {})


def test_truncation_and_excess_detail_round_trip():
    result = {"violations": [{}] * 3, "violations_total": 1234}
    assert engine.truncation_notice(result) == (
        "Retained 3 of 1,234 violations."
    )
    matcher = SimpleNamespace(
        excess_by_ack={7: 4},
        ack_info={7: {"column": "a", "rule": "allowed",
                      "excess_reasons": {"ceiling": 4}}},
    )
    detail = engine._excess_detail(matcher)
    assert detail[0]["acknowledgement_id"] == 7
    assert detail[0]["excess"] == 4
    assert engine._excess_detail(SimpleNamespace()) == []
