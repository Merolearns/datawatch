"""Track OL pins: archived-week rendering lives in events_report_archive.

The block moved verbatim out of events_report.report. These pins
cover identity of the re-export, leaf isolation, and byte-identical
rendered output for the archived-week path.
"""

import pickle
import sqlite3
import subprocess
import sys

import events_report
import events_report_archive
from events_report_archive import archived_week_report

WEEK = "2024-01-03"  # week_start -> 2024-01-01, outside retention

EXPECTED_WITH_SNAPSHOT = (
    "DataWatch weekly measurement: 2024-01-01 to 2024-01-08 (UTC, end exclusive)\n"
    "Raw detail is outside the 13 calendar month retention window.\n"
    "Saved weekly aggregates: source | metric | value\n"
    "organic | checker runs | 10\n"
    "organic | signups | 3\n"
    "pilot | signups | 1\n"
    "MRR: not available until billing exists.\n"
    "Decision: Keep the pilot small."
)

EXPECTED_EMPTY = (
    "DataWatch weekly measurement: 2024-01-01 to 2024-01-08 (UTC, end exclusive)\n"
    "Raw detail is outside the 13 calendar month retention window.\n"
    "Counts unavailable: no saved aggregate snapshot.\n"
    "MRR: not available until billing exists.\n"
    "Decision: No decision recorded."
)


def _conn(with_snapshot=True):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE measurement_weekly_aggregates (
          week_start TEXT, source TEXT, metric TEXT, value INTEGER, generated_at TEXT,
          PRIMARY KEY (week_start, source, metric));
        CREATE TABLE measurement_weekly_decisions (
          week_start TEXT PRIMARY KEY, decision TEXT NOT NULL, updated_at TEXT NOT NULL);
        """
    )
    if with_snapshot:
        conn.executemany(
            "INSERT INTO measurement_weekly_aggregates VALUES (?,?,?,?,?)",
            [
                ("2024-01-01", "organic", "signups", 3, "2024-01-08T00:00:00+00:00"),
                ("2024-01-01", "organic", "checker runs", 10, "2024-01-08T00:00:00+00:00"),
                ("2024-01-01", "pilot", "signups", 1, "2024-01-08T00:00:00+00:00"),
            ],
        )
        conn.execute(
            "INSERT INTO measurement_weekly_decisions VALUES (?,?,?)",
            ("2024-01-01", "Keep the pilot small.", "2024-01-08T00:00:00+00:00"),
        )
    return conn


def test_reexport_identity():
    assert events_report.archived_week_report is archived_week_report
    assert events_report_archive.archived_week_report is archived_week_report
    assert archived_week_report.__module__ == "events_report_archive"


def test_leaf_isolation():
    code = (
        "import sys; import events_report_archive;"
        " assert 'events_report' not in sys.modules;"
        " assert 'events' not in sys.modules; print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_report_archived_week_with_snapshot_byte_identical():
    assert events_report.report(_conn(True), week=WEEK) == EXPECTED_WITH_SNAPSHOT


def test_report_archived_week_empty_byte_identical():
    assert events_report.report(_conn(False), week=WEEK) == EXPECTED_EMPTY


def test_leaf_direct_matches_report():
    from datetime import date, timedelta

    start = date(2024, 1, 1)
    end = start + timedelta(days=7)
    assert archived_week_report(_conn(True), start, end) == EXPECTED_WITH_SNAPSHOT
    assert archived_week_report(_conn(False), start, end) == EXPECTED_EMPTY


def test_pickle_by_leaf_path():
    blob = pickle.dumps(archived_week_report)
    assert pickle.loads(blob) is archived_week_report
