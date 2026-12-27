"""Pin tests for the events report decision read extraction (track VF).

The decision read (the recorded-decision lookup and its
rendered line) moved from an inline block in events_report.report
into events_report_decision.decision_line. These pins hold the
identity chain, the module home, the leaf isolation, the pickle
path, the exact line wording in both the recorded and the
unrecorded case, a full report round trip, and the patch
governance in both directions.
"""

import os
import pickle
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, timedelta

import events_report
import events_report_decision
from events_report_decision import decision_line

DECISIONS_DDL = (
    "CREATE TABLE measurement_weekly_decisions ("
    "week_start TEXT PRIMARY KEY, decision TEXT NOT NULL,"
    " updated_at TEXT NOT NULL)"
)


def _conn(rows=()):
    conn = sqlite3.connect(":memory:")
    conn.execute(DECISIONS_DDL)
    conn.executemany(
        "INSERT INTO measurement_weekly_decisions VALUES (?,?,?)", rows
    )
    return conn


def test_reexport_identity():
    assert events_report.decision_line is decision_line
    assert events_report.decision_line is events_report_decision.decision_line


def test_module_home():
    assert decision_line.__module__ == "events_report_decision"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import events_report_decision\n"
        "assert 'events_report' not in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.abspath(__file__)) + "/..",
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path_protocol2():
    blob = pickle.dumps(decision_line, protocol=2)
    assert pickle.loads(blob) is decision_line


def test_decision_line_recorded():
    conn = _conn([("2026-12-21", "Keep the closed pilot.", "2026-12-22T00:00:00+00:00")])
    assert decision_line(conn, date(2026, 12, 21)) == "Decision: Keep the closed pilot."


def test_decision_line_unrecorded():
    conn = _conn()
    assert decision_line(conn, date(2026, 12, 21)) == "Decision: No decision recorded."


def test_decision_line_other_week_not_used():
    conn = _conn([("2026-12-14", "Earlier week call.", "2026-12-15T00:00:00+00:00")])
    assert decision_line(conn, date(2026, 12, 21)) == "Decision: No decision recorded."
    assert decision_line(conn, date(2026, 12, 14)) == "Decision: Earlier week call."


def test_decision_line_empty_text_row_still_wins():
    conn = _conn([("2026-12-21", "", "2026-12-22T00:00:00+00:00")])
    assert decision_line(conn, date(2026, 12, 21)) == "Decision: "


def test_decision_line_accepts_string_start_via_str():
    conn = _conn([("2026-12-21", "Dated.", "2026-12-22T00:00:00+00:00")])
    # report passes a date; the lookup stringifies it, so an
    # equivalent date object for the same week finds the row.
    assert decision_line(conn, date(2026, 12, 21)) == "Decision: Dated."


def _seeded_report_conn(tmpdir):
    import store

    db_path = os.path.join(tmpdir, "vf.db")
    store.init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    start = events_report.week_start(None)
    day = str(start + timedelta(days=1)) + "T12:00:00+00:00"
    conn.executemany(
        "INSERT INTO measurement_events (event_type, occurred_at, source,"
        " user_id, anon_id_hash, dataset_id, pilot_id, properties_json)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [
            ("signup_completed", day, "organic", 1, None, None, None, "{}"),
            ("run_completed", day, "organic", 1, None, 10, None, "{}"),
        ],
    )
    conn.commit()
    return conn, start


def test_report_round_trip_decision_lines():
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, start = _seeded_report_conn(tmpdir)
        text = events_report.report(conn, None)
        assert text.splitlines()[-1] == "Decision: No decision recorded."
        conn.execute(
            "INSERT OR REPLACE INTO measurement_weekly_decisions VALUES (?,?,?)",
            (str(start), "Ship the pilot invite.", events_report.now()),
        )
        conn.commit()
        text = events_report.report(conn, None)
        assert text.splitlines()[-1] == "Decision: Ship the pilot invite."
        # The decision line is present exactly once.
        assert text.count("Decision:") == 1


def test_patch_on_events_report_intercepts_report():
    with tempfile.TemporaryDirectory() as tmpdir:
        conn, start = _seeded_report_conn(tmpdir)
        original = events_report.decision_line
        events_report.decision_line = lambda c, s: "Decision: sentinel."
        try:
            text = events_report.report(conn, None)
        finally:
            events_report.decision_line = original
        assert text.splitlines()[-1] == "Decision: sentinel."


def test_patch_on_leaf_does_not_rebind_events_report():
    assert events_report_decision.decision_line is decision_line
    sentinel = lambda c, s: "Decision: leaf sentinel."  # noqa: E731
    events_report_decision.decision_line = sentinel
    try:
        assert events_report.decision_line is decision_line
        assert events_report.decision_line is not sentinel
    finally:
        events_report_decision.decision_line = decision_line
