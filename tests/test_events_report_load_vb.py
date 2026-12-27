"""Track VB pins: weekly report window loading in events_report_load.

The window loading (row decoding plus the bounded two-week
read and its split into the current and prior weeks) moved
from a nested function and inline block in events_report.report
into the events_report_load leaf. These pins hold the identity
chain, the module homes, the leaf isolation, the pickle path,
the decode and split behavior, and the patch governance in
both directions: a patch on the events_report bindings governs
report, and a patch on the leaf bindings does not rebind
events_report, while the leaf's own load_event binding governs
the window decode inside load_window.
"""

import pickle
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import events_report
import events_report_load
import store

ROOT = Path(__file__).resolve().parent.parent


def _conn(tmp_path):
    db_path = str(tmp_path / "vb.db")
    store.init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _insert(conn, event_type, occurred_at, props="{}"):
    conn.execute(
        "INSERT INTO measurement_events (event_type,occurred_at,source,"
        "user_id,anon_id_hash,dataset_id,pilot_id,properties_json)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (event_type, occurred_at, "organic", None, None, None, None, props),
    )
    conn.commit()


def _week():
    start = events_report.week_start()
    return start, start - timedelta(days=7), start + timedelta(days=7)


def test_reexport_identity():
    assert events_report.load_event is events_report_load.load_event
    assert events_report.load_window is events_report_load.load_window


def test_module_homes():
    assert events_report_load.load_event.__module__ == "events_report_load"
    assert events_report_load.load_window.__module__ == "events_report_load"
    assert events_report.report.__module__ == "events_report"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import events_report_load\n"
        "assert 'events_report' not in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_both_import_orders_subprocess():
    body = (
        "import sqlite3\n"
        "import events_report_load\n"
        "conn = sqlite3.connect(':memory:')\n"
        "conn.row_factory = sqlite3.Row\n"
        "conn.execute('CREATE TABLE measurement_events (id INTEGER PRIMARY"
        " KEY, event_type TEXT, occurred_at TEXT, source TEXT, user_id"
        " INTEGER, anon_id_hash TEXT, dataset_id INTEGER, pilot_id INTEGER,"
        " properties_json TEXT)')\n"
        "from datetime import date, timedelta\n"
        "start = date(2026, 12, 21)\n"
        "current, prior = events_report_load.load_window("
        "conn, start - timedelta(days=7), start, start + timedelta(days=7))\n"
        "assert current == [] and prior == []\n"
    )
    for first in ("events_report_load", "events_report"):
        other = "events_report" if first == "events_report_load" else "events_report_load"
        code = f"import {first}\nimport {other}\n" + body
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for func in (events_report_load.load_event, events_report_load.load_window):
        restored = pickle.loads(pickle.dumps(func, protocol=2))
        assert restored is func


def test_load_event_decodes_row():
    row = {
        "event_type": "checker_page_view",
        "occurred_at": "2026-12-21T01:30:00+14:00",
        "properties_json": '{"template_slug": "xero"}',
        "source": "organic",
    }
    e = events_report_load.load_event(row)
    assert e["props"] == {"template_slug": "xero"}
    assert e["day"] == date(2026, 12, 20)
    assert e["event_type"] == "checker_page_view"
    assert "props" not in row and "day" not in row


def test_load_window_splits_by_utc_day(tmp_path):
    conn = _conn(tmp_path)
    start, previous, end = _week()
    current_plain = f"{start + timedelta(days=1)}T10:00:00+00:00"
    prior_plain = f"{start - timedelta(days=3)}T10:00:00+00:00"
    offset_into_prior = f"{start}T01:30:00+14:00"
    string_before_window = f"{start - timedelta(days=8)}T23:30:00-02:00"
    after_end = f"{end + timedelta(days=1)}T10:00:00+00:00"
    long_before = f"{start - timedelta(days=21)}T10:00:00+00:00"
    for stamp in (
        current_plain,
        prior_plain,
        offset_into_prior,
        string_before_window,
        after_end,
        long_before,
    ):
        _insert(conn, "checker_page_view", stamp)
    current, prior = events_report_load.load_window(conn, previous, start, end)
    assert [e["occurred_at"] for e in current] == [current_plain]
    assert [e["occurred_at"] for e in prior] == [
        string_before_window,
        prior_plain,
        offset_into_prior,
    ]
    assert all(isinstance(e["day"], date) for e in current + prior)
    assert all(e["props"] == {} for e in current + prior)


def test_load_window_empty(tmp_path):
    conn = _conn(tmp_path)
    start, previous, end = _week()
    assert events_report_load.load_window(conn, previous, start, end) == ([], [])


def test_report_round_trip(tmp_path):
    conn = _conn(tmp_path)
    start, previous, end = _week()
    _insert(conn, "checker_page_view", f"{start + timedelta(days=1)}T10:00:00+00:00")
    _insert(conn, "signup_completed", f"{start - timedelta(days=2)}T10:00:00+00:00")
    conn.execute(
        "INSERT INTO measurement_weekly_decisions VALUES (?,?,?)",
        (str(start), "Keep piloting.", "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    text = events_report.report(conn, week=str(start))
    lines = text.split("\n")
    assert lines[0] == (
        f"DataWatch weekly measurement: {start} to {end} (UTC, end exclusive)"
    )
    assert lines[-1] == "Decision: Keep piloting."


def test_patch_on_events_report_load_window_governs_report(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    start, _, _ = _week()

    def boom(conn, previous, start, end):
        raise RuntimeError("sentinel window")

    monkeypatch.setattr(events_report, "load_window", boom)
    try:
        events_report.report(conn, week=str(start))
    except RuntimeError as exc:
        assert str(exc) == "sentinel window"
    else:
        raise AssertionError("report did not resolve load_window through events_report")


def test_patch_on_leaf_load_window_does_not_rebind_report(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    start, _, _ = _week()

    def boom(conn, previous, start, end):
        raise RuntimeError("leaf sentinel")

    monkeypatch.setattr(events_report_load, "load_window", boom)
    text = events_report.report(conn, week=str(start))
    assert text.startswith("DataWatch weekly measurement:")


def test_patch_on_leaf_load_event_governs_window_decode(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    start, previous, end = _week()
    _insert(conn, "checker_page_view", f"{start + timedelta(days=1)}T10:00:00+00:00")
    _insert(conn, "checker_page_view", f"{start - timedelta(days=1)}T10:00:00+00:00")
    seen = []
    original = events_report_load.load_event

    def counting(row):
        seen.append(row["occurred_at"])
        return original(row)

    monkeypatch.setattr(events_report_load, "load_event", counting)
    current, prior = events_report_load.load_window(conn, previous, start, end)
    assert len(seen) == 2
    assert len(current) == 1 and len(prior) == 1


def _capture_sections(monkeypatch):
    captured = {}

    def fake_headline(current, prior, actor, eligible):
        return [], {}

    def fake_stage(conn, pilots, start, end, load):
        captured["stage_load"] = load
        return [], {}

    def fake_pilot(conn, pilots, end, load):
        captured["pilot_load"] = load
        return []

    monkeypatch.setattr(events_report, "headline_lines", fake_headline)
    monkeypatch.setattr(events_report, "stage_lines", fake_stage)
    monkeypatch.setattr(events_report, "pilot_lines", fake_pilot)
    return captured


def test_report_passes_its_own_load_event_binding(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    start, _, _ = _week()
    captured = _capture_sections(monkeypatch)
    events_report.report(conn, week=str(start))
    assert captured["stage_load"] is events_report.load_event
    assert captured["pilot_load"] is events_report.load_event
    assert captured["stage_load"] is events_report_load.load_event


def test_patch_on_events_report_load_event_reaches_sections(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    start, _, _ = _week()
    captured = _capture_sections(monkeypatch)

    def sentinel(row):
        return row

    monkeypatch.setattr(events_report, "load_event", sentinel)
    events_report.report(conn, week=str(start))
    assert captured["stage_load"] is sentinel
    assert captured["pilot_load"] is sentinel
