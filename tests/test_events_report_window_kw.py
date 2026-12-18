"""Track KW pins: report window helpers live in events_report_window."""

import subprocess
import sys
from datetime import date

import events
import events_report
import events_report_window
import store

MOVED = ["FUNNEL", "now", "retention_cutoff", "week_start"]


def test_moved_names_identical():
    for name in MOVED:
        leaf = getattr(events_report_window, name)
        assert getattr(events_report, name) is leaf, name
        assert getattr(events, name) is leaf, name


def test_leaf_imports_without_events():
    code = (
        "import sys, events_report_window; "
        "assert 'events' not in sys.modules; "
        "assert 'events_report' not in sys.modules; "
        "print(len(events_report_window.FUNNEL))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert int(out.stdout.strip()) == len(events_report_window.FUNNEL)


def test_window_helpers_round_trip():
    assert events_report_window.week_start("2026-12-13") == date(2026, 12, 7)
    assert events_report_window.week_start("2026-12-07") == date(2026, 12, 7)
    cutoff = events_report_window.retention_cutoff("2026-12-17T00:00:00+00:00")
    assert (cutoff.year, cutoff.month, cutoff.day) == (2025, 11, 17)
    # Month-end clamp: Jan 31 minus 13 months lands on Dec 31.
    cutoff = events_report_window.retention_cutoff("2026-01-31T00:00:00+00:00")
    assert (cutoff.year, cutoff.month, cutoff.day) == (2024, 12, 31)
    assert events_report_window.now().endswith("+00:00")
    assert events_report_window.FUNNEL[0][0] == "page view"


def test_report_round_trip(tmp_path):
    path = str(tmp_path / "report.db")
    store.init_db(path)
    with events.connect(path) as conn:
        events.record(conn, "checker_page_view", {})
        text = events_report.report(conn)
    assert "DataWatch weekly measurement:" in text
    assert "page view" in text
    assert "MRR: not available" in text
