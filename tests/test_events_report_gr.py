"""Track GR pins: weekly report slice lives in events_report."""

import subprocess
import sys
from datetime import date

import events
import events_report
import store

MOVED = ["FUNNEL", "now", "report", "retention_cutoff", "week_start"]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(events, name) is getattr(events_report, name), name


def test_leaf_imports_without_events():
    code = (
        "import sys, events_report; "
        "assert 'events' not in sys.modules; "
        "print(len(events_report.FUNNEL))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert int(out.stdout.strip()) == len(events_report.FUNNEL)


def test_date_helpers_round_trip():
    assert events_report.week_start("2026-12-13") == date(2026, 12, 7)
    assert events_report.week_start("2026-12-07") == date(2026, 12, 7)
    cutoff = events_report.retention_cutoff("2026-12-17T00:00:00+00:00")
    assert (cutoff.year, cutoff.month, cutoff.day) == (2025, 11, 17)
    assert events_report.now().endswith("+00:00")


def test_report_round_trip(tmp_path):
    path = str(tmp_path / "report.db")
    store.init_db(path)
    with events.connect(path) as conn:
        events.record(conn, "checker_page_view", {})
        text = events_report.report(conn)
    assert "DataWatch weekly measurement:" in text
    assert "page view" in text
    assert "MRR: not available" in text
