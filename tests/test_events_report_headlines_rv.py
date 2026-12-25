"""Track RV pins: headline section lives in events_report_headlines.

The block moved verbatim out of events_report.report. These pins
cover the re-export identity, the leaf as patch target, leaf
isolation, pickle paths, and headline round trips (direct leaf
calls and a full report run).
"""

import pickle
import sqlite3
import subprocess
import sys

import dbconn
import events_init_schema
import events_report
import events_report_headlines
from events_report_headlines import headline_lines


def _actor(e):
    if e["pilot_id"]:
        return ("pilot", e["pilot_id"])
    if e["user_id"]:
        return ("user", e["user_id"])
    return None


def _eligible(e, types):
    return e["event_type"] in types


def _ev(typ, source="organic", user=None, pilot=None):
    return {
        "event_type": typ,
        "source": source,
        "user_id": user,
        "pilot_id": pilot,
    }


def test_reexport_identity():
    assert events_report.headline_lines is headline_lines


def test_module_home():
    assert headline_lines.__module__ == "events_report_headlines"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import events_report_headlines;"
        " sys.exit(0 if 'events_report' not in sys.modules else 1)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr


def test_pickle_by_leaf_path():
    blob = pickle.dumps(headline_lines, protocol=2)
    assert pickle.loads(blob) is headline_lines


def test_old_path_pickle_resolves_through_reexport():
    blob = b"cevents_report\nheadline_lines\n."
    assert pickle.loads(blob) is headline_lines


def test_headline_round_trip_counts():
    current = [
        _ev("signup_completed", user=1),
        _ev("signup_completed", user=2),
        _ev("contract_repeat_3", user=1),
        _ev("price_stated", source="pilot", pilot=1),
        _ev("price_stated", source="pilot", pilot=1),
        _ev("price_stated", source="pilot", pilot=2),
        _ev("paid_pilot_started", source="pilot", pilot=1),
        _ev("checker_run_completed", user=1),
    ]
    prior = [
        _ev("signup_completed", user=3),
        _ev("contract_repeat_3", user=3),
        _ev("contract_repeat_3", user=4),
    ]
    lines, metrics = headline_lines(current, prior, _actor, _eligible)
    assert lines == [
        "repeat-3 contracts: 1 | 2 | -1",
        "stated prices: 2 | 0 | +2",
        "paid pilots: 1 | 0 | +1",
        "checker runs: 1 | 0 | +1",
        "signups: 2 | 1 | +1",
        "first contracts: 0 | 0 | +0",
        "inferred contract drafts: 0 | 0 | +0",
        "template suggestions: 0 | 0 | +0",
        "sample datasets: 0 | 0 | +0",
    ]
    assert metrics["organic", "signups"] == 2
    assert metrics["pilot", "signups"] == 0
    assert metrics["pilot", "stated prices"] == 2
    assert metrics["organic", "stated prices"] == 0
    assert metrics["organic", "repeat-3 contracts"] == 1


def test_headline_eligibility_is_caller_supplied():
    # A price_stated event the caller's predicate rejects (response
    # not stated) must not count, exactly as report's predicate does.
    def eligible(e, types):
        return e["event_type"] in types and e.get("ok", True)

    declined = _ev("price_stated", source="pilot", pilot=1)
    declined["ok"] = False
    lines, metrics = headline_lines([declined], [], _actor, eligible)
    assert "stated prices: 0 | 0 | +0" in lines
    assert metrics["pilot", "stated prices"] == 0


def _empty_conn():
    conn = dbconn.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, created_at TEXT)")
    conn.execute(
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER, created_at TEXT)"
    )
    events_init_schema.init_schema(conn)
    return conn


def test_report_round_trip_headline_positions():
    conn = _empty_conn()
    text = events_report.report(conn, week="2026-12-07")
    lines = text.splitlines()
    head = lines.index("Headline (events this week, previous week, change):")
    assert lines[head + 1] == "repeat-3 contracts: 0 | 0 | +0"
    assert lines[head + 2] == "stated prices: 0 | 0 | +0"
    assert lines[head + 9] == "sample datasets: 0 | 0 | +0"


def test_report_resolves_through_reexport_binding(monkeypatch):
    conn = _empty_conn()

    def fake(current, prior, actor, eligible):
        return ["SENTINEL HEADLINE"], {("organic", "signups"): 7}

    monkeypatch.setattr(events_report, "headline_lines", fake)
    text = events_report.report(conn, week="2026-12-07", save_snapshot=True)
    assert "SENTINEL HEADLINE" in text
    row = conn.execute(
        "SELECT value FROM measurement_weekly_aggregates"
        " WHERE metric='signups' AND source='organic'"
    ).fetchone()
    assert row[0] == 7


def test_leaf_patch_does_not_reach_report_binding(monkeypatch):
    def fake(current, prior, actor, eligible):
        return ["LEAF SENTINEL"], {}

    monkeypatch.setattr(events_report_headlines, "headline_lines", fake)
    assert events_report.headline_lines is not fake
    conn = _empty_conn()
    text = events_report.report(conn, week="2026-12-07")
    assert "LEAF SENTINEL" not in text
