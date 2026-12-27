"""Track US pins: weekly report snapshot saving lives in events_report_snapshot.

The block moved verbatim out of events_report.report. These pins
hold the re-export identity, the module home, the clock seam
(report passes its own now binding in), the patch asymmetry, and
the replace-the-week round trip.
"""

import pickle
import sqlite3
import subprocess
import sys
from datetime import date

import events_init_schema
import events_report
import events_report_snapshot
from events_report_snapshot import save_weekly_snapshot

WEEK = "2026-12-23"
WEEK_START = "2026-12-21"


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER, created_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE runs (id INTEGER PRIMARY KEY, dataset_id INTEGER, created_at TEXT)"
    )
    events_init_schema.init_schema(conn)
    return conn


def _seed_event(conn):
    conn.execute(
        "INSERT INTO measurement_events"
        " (occurred_at, event_type, source, anon_id_hash, user_id, pilot_id, properties_json)"
        " VALUES (?,?,?,?,?,?,?)",
        ("2026-12-22T09:00:00+00:00", "signup_completed", "organic", None, 7, None, "{}"),
    )
    conn.commit()


def _snapshot_rows(conn):
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT week_start, source, metric, value, generated_at"
            " FROM measurement_weekly_aggregates ORDER BY source, metric"
        )
    ]


def test_reexport_identity():
    assert events_report.save_weekly_snapshot is save_weekly_snapshot


def test_module_home():
    assert save_weekly_snapshot.__module__ == "events_report_snapshot"
    assert events_report.report.__module__ == "events_report"


def test_leaf_isolation_subprocess():
    code = (
        "import sys; import events_report_snapshot;"
        " assert 'events_report' not in sys.modules;"
        " assert 'events' not in sys.modules;"
        " print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path_protocol_2():
    blob = pickle.dumps(save_weekly_snapshot, protocol=2)
    assert pickle.loads(blob) is save_weekly_snapshot


def test_direct_round_trip_replaces_week():
    conn = _conn()
    metrics = {("organic", "signups"): 3, ("pilot", "signups"): 1}
    save_weekly_snapshot(conn, WEEK_START, metrics, lambda: "STAMP-1")
    assert _snapshot_rows(conn) == [
        (WEEK_START, "organic", "signups", 3, "STAMP-1"),
        (WEEK_START, "pilot", "signups", 1, "STAMP-1"),
    ]
    save_weekly_snapshot(conn, WEEK_START, {("organic", "signups"): 5}, lambda: "STAMP-2")
    assert _snapshot_rows(conn) == [
        (WEEK_START, "organic", "signups", 5, "STAMP-2"),
    ]


def test_direct_save_leaves_other_weeks():
    conn = _conn()
    save_weekly_snapshot(conn, "2026-12-14", {("organic", "signups"): 2}, lambda: "S1")
    save_weekly_snapshot(conn, WEEK_START, {("organic", "signups"): 9}, lambda: "S2")
    rows = _snapshot_rows(conn)
    assert (("2026-12-14", "organic", "signups", 2, "S1") in rows) is True
    assert len(rows) == 2


def test_report_save_uses_report_now_binding(monkeypatch):
    conn = _conn()
    _seed_event(conn)
    monkeypatch.setattr(events_report, "now", lambda: "2026-12-26T00:00:00+00:00")
    events_report.report(conn, WEEK, save_snapshot=True)
    rows = _snapshot_rows(conn)
    assert rows
    assert {r[0] for r in rows} == {WEEK_START}
    assert {r[4] for r in rows} == {"2026-12-26T00:00:00+00:00"}


def test_report_without_save_writes_nothing():
    conn = _conn()
    _seed_event(conn)
    events_report.report(conn, WEEK)
    assert _snapshot_rows(conn) == []


def test_report_resave_is_stable():
    conn = _conn()
    _seed_event(conn)
    events_report.report(conn, WEEK, save_snapshot=True)
    first = _snapshot_rows(conn)
    events_report.report(conn, WEEK, save_snapshot=True)
    second = _snapshot_rows(conn)
    strip = lambda rows: [r[:4] for r in rows]  # noqa: E731
    assert strip(first) == strip(second)
    assert first


def test_patch_on_events_report_intercepts(monkeypatch):
    conn = _conn()
    _seed_event(conn)
    calls = []
    monkeypatch.setattr(
        events_report,
        "save_weekly_snapshot",
        lambda c, s, m, n: calls.append((s, dict(m))),
    )
    events_report.report(conn, WEEK, save_snapshot=True)
    assert len(calls) == 1
    assert calls[0][0] == date(2026, 12, 21)
    assert _snapshot_rows(conn) == []


def test_patch_on_leaf_does_not_rebind_report(monkeypatch):
    conn = _conn()
    _seed_event(conn)
    calls = []
    monkeypatch.setattr(
        events_report_snapshot,
        "save_weekly_snapshot",
        lambda c, s, m, n: calls.append(s),
    )
    events_report.report(conn, WEEK, save_snapshot=True)
    assert calls == []
    assert _snapshot_rows(conn)
