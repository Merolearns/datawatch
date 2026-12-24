"""Track QK pins: the pilot stage section lives in events_report_stages.

The block moved verbatim out of events_report.report. These pins
cover identity, leaf isolation, pickle resolution, and round trips
of the section lines and metrics.
"""

import json
import pickle
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timezone

import events_report
import events_report_stages
from events_init_schema import init_schema
from events_report_stages import stage_lines


def _load(row):
    e = dict(row)
    e["props"] = json.loads(e["properties_json"])
    e["day"] = (
        datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date()
    )
    return e


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    conn.execute(
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER, created_at TEXT)"
    )
    init_schema(conn)
    return conn


def _pilot(conn, pid, stage, paid=None, user_id=None):
    conn.execute(
        "INSERT INTO pilot_records VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            pid,
            user_id,
            f"Pilot {pid}",
            stage,
            None,
            None,
            paid,
            None,
            None,
            None,
            "2026-12-01T00:00:00+00:00",
            "2026-12-01T00:00:00+00:00",
        ),
    )
    return dict(conn.execute("SELECT * FROM pilot_records WHERE id=?", (pid,)).fetchone())


def _stage_event(conn, pilot_id, stage, at):
    conn.execute(
        "INSERT INTO measurement_events (event_type, occurred_at, source, user_id,"
        " anon_id_hash, dataset_id, pilot_id, properties_json)"
        " VALUES ('pilot_stage_changed', ?, 'pilot', NULL, NULL, NULL, ?, ?)",
        (at, pilot_id, json.dumps({"stage": stage})),
    )


START = date(2026, 12, 7)
END = date(2026, 12, 14)


def test_identity_and_module_home():
    assert events_report.stage_lines is stage_lines
    assert events_report_stages.stage_lines is stage_lines
    assert stage_lines.__module__ == "events_report_stages"


def test_leaf_isolation():
    code = (
        "import sys; import events_report_stages;"
        " assert 'events_report' not in sys.modules;"
        " assert 'events' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    data = pickle.dumps(stage_lines)
    assert b"events_report_stages" in data
    assert pickle.loads(data) is stage_lines


def test_hand_built_reexport_path_pickle_resolves():
    data = b"cevents_report\nstage_lines\n."
    assert pickle.loads(data) is stage_lines


def test_stage_lines_round_trip():
    conn = _conn()
    p1 = _pilot(conn, 1, "repeat", paid=0, user_id=None)
    p2 = _pilot(conn, 2, "priced", paid=7900)
    p3 = _pilot(conn, 3, "churned")
    _stage_event(conn, 1, "activated", "2026-12-01T09:00:00+00:00")
    _stage_event(conn, 1, "repeat", "2026-12-09T09:00:00+00:00")
    _stage_event(conn, 2, "activated", "2026-11-20T09:00:00+00:00")
    _stage_event(conn, 2, "priced", "2026-12-10T09:00:00+00:00")
    _stage_event(conn, 3, "recruited", "2026-11-15T09:00:00+00:00")
    _stage_event(conn, 3, "churned", "2026-12-08T09:00:00+00:00")
    lines, metrics = stage_lines(conn, [p1, p2, p3], START, END, _load)
    assert lines == [
        "active pilots activated: 0 | 2 | -2",
        "active pilots repeat: 1 | 0 | +1",
        "active pilots forwarded: 0 | 0 | +0",
        "active pilots priced: 1 | 0 | +1",
        "active pilots paid: 0 | 0 | +0",
        'Active pilots by recorded stage (current state): {"priced": 1, "repeat": 1}',
        "MRR: not available until billing exists.",
        "Recorded paid pilot amounts (current records, cents): 7900",
        "Funnel: step | organic actors (conversion) | pilot actors (conversion)",
    ]
    assert metrics == {
        ("pilot", "active pilots activated"): 0,
        ("pilot", "active pilots repeat"): 1,
        ("pilot", "active pilots forwarded"): 0,
        ("pilot", "active pilots priced"): 1,
        ("pilot", "active pilots paid"): 0,
    }


def test_stage_lines_empty_pilots():
    conn = _conn()
    lines, metrics = stage_lines(conn, [], START, END, _load)
    assert lines[0] == "active pilots activated: 0 | 0 | +0"
    assert lines[-4] == (
        "Active pilots by recorded stage (current state): {}"
    )
    assert lines[-2] == "Recorded paid pilot amounts (current records, cents): 0"
    assert metrics[("pilot", "active pilots paid")] == 0


def test_stage_change_at_end_boundary_excluded():
    conn = _conn()
    p1 = _pilot(conn, 1, "repeat")
    _stage_event(conn, 1, "activated", "2026-12-01T09:00:00+00:00")
    # A change on the end date itself is outside both boundaries' state
    # for the start count and lands in active_now only if day < end.
    _stage_event(conn, 1, "repeat", "2026-12-14T00:00:00+00:00")
    lines, _metrics = stage_lines(conn, [p1], START, END, _load)
    assert "active pilots activated: 1 | 1 | +0" in lines
    assert "active pilots repeat: 0 | 0 | +0" in lines


def test_report_round_trip_stage_section_in_order():
    conn = _conn()
    _pilot(conn, 1, "repeat", paid=100, user_id=None)
    _stage_event(conn, 1, "activated", "2026-12-01T09:00:00+00:00")
    _stage_event(conn, 1, "repeat", "2026-12-09T09:00:00+00:00")
    text = events_report.report(conn, week="2026-12-07")
    section = [
        "active pilots activated: 0 | 1 | -1",
        "active pilots repeat: 1 | 0 | +1",
        'Active pilots by recorded stage (current state): {"repeat": 1}',
        "MRR: not available until billing exists.",
        "Recorded paid pilot amounts (current records, cents): 100",
        "Funnel: step | organic actors (conversion) | pilot actors (conversion)",
    ]
    positions = [text.index(line) for line in section]
    assert positions == sorted(positions)
    headline = text.index("Headline (events this week, previous week, change):")
    pilots_header = text.index("Pilots (retained event history")
    assert headline < positions[0] < positions[-1] < pilots_header
