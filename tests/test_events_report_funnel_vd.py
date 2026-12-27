"""Track VD pins: the funnel, template leaderboard, and checker
failure pass of the weekly report lives in events_report_funnel.

Pins cover: re-export identity at the events_report hop, module
homes, the shared FUNNEL and SOURCES identity at every hop,
leaf isolation in a subprocess, pickle by the leaf path at
protocol 2, direct leaf round trips with exact section lines
and metrics, a seeded report round trip, and patch governance
in both directions (a patch on the events_report binding
governs report; a patch on the leaf attribute does not rebind
events_report; report passes its own eligible binding in).
"""

import pickle
import sqlite3
import subprocess
import sys

import events_report
import events_report_funnel
import events_report_window
import events_schema
from events_report_eligible import eligible as real_eligible


def _actor(e):
    return e["actor"]


def _event(event_type, source, actor, props=None):
    return {
        "event_type": event_type,
        "source": source,
        "actor": actor,
        "props": props or {},
    }


def _sample_events():
    return [
        _event("checker_page_view", "organic", ("user", 1), {"template_slug": "a"}),
        _event("checker_page_view", "organic", ("user", 1), {"template_slug": "a"}),
        _event("checker_page_view", "pilot", ("pilot", 3), {"template_slug": "b"}),
        _event("checker_run_completed", "organic", ("user", 1), {"template_slug": "a"}),
        _event("checker_download", "organic", None, {"template_slug": "a"}),
        _event("signup_completed", "organic", ("user", 2)),
        _event("contract_saved", "organic", ("user", 2), {"is_first_contract": True}),
        _event("contract_saved", "organic", ("user", 2), {"is_first_contract": False}),
        _event("checker_run_failed", "organic", None, {"failure_class": "x"}),
        _event("checker_run_failed", "pilot", None),
    ]


def test_reexport_identity():
    assert events_report.funnel_lines is events_report_funnel.funnel_lines


def test_module_homes():
    assert events_report_funnel.funnel_lines.__module__ == "events_report_funnel"
    assert events_report.report.__module__ == "events_report"


def test_shared_constants_identity():
    assert events_report_funnel.FUNNEL is events_report_window.FUNNEL
    assert events_report.FUNNEL is events_report_funnel.FUNNEL
    assert events_report_funnel.SOURCES is events_schema.SOURCES
    assert events_report.SOURCES is events_report_funnel.SOURCES


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import events_report_funnel\n"
        "assert 'events_report' not in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "isolated"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(events_report_funnel.funnel_lines, protocol=2)
    assert pickle.loads(blob) is events_report_funnel.funnel_lines


def test_direct_leaf_exact_lines_and_metrics():
    metrics = {}
    lines, failures = events_report_funnel.funnel_lines(
        _sample_events(), _actor, real_eligible, metrics
    )
    assert lines == [
        "page view | 1 (n/a) | 1 (n/a)",
        "checker run completed | 1 (100.0%) | 0 (0.0%)",
        "checker download beacon | 0 (0.0%) | 0 (n/a)",
        "signup | 1 (n/a) | 0 (n/a)",
        "first contract | 1 (100.0%) | 0 (n/a)",
        "contract run | 0 (0.0%) | 0 (n/a)",
        "repeat-3 | 0 (n/a) | 0 (n/a)",
        "share opened or second contract | 0 (n/a) | 0 (n/a)",
        "price stated | 0 (n/a) | 0 (n/a)",
        "paid pilot | 0 (n/a) | 0 (n/a)",
        "Template leaderboard: source | slug | page views | runs | download beacons | signups",
        "organic | a | 2 | 1 | 1 | 0",
        "organic | unknown | 0 | 0 | 0 | 1",
        "pilot | b | 1 | 0 | 0 | 0",
    ]
    assert failures == {"x": 1, "other": 1}
    assert metrics["organic", "funnel:page view"] == 1
    assert metrics["pilot", "funnel:page view"] == 1
    assert metrics["organic", "funnel:first contract"] == 1
    assert metrics["organic", "template:a:checker_page_view"] == 2
    assert metrics["organic", "template:a:checker_download"] == 1
    assert metrics["organic", "template:unknown:signup_completed"] == 1
    assert metrics["pilot", "template:b:checker_page_view"] == 1
    assert metrics["organic", "failure:x"] == 1
    assert metrics["pilot", "failure:x"] == 0
    assert metrics["organic", "failure:other"] == 0
    assert metrics["pilot", "failure:other"] == 1


def test_direct_leaf_eligibility_gates_funnel_not_leaderboard():
    metrics = {}
    lines, _failures = events_report_funnel.funnel_lines(
        _sample_events(), _actor, lambda e, types: False, metrics
    )
    assert lines[0] == "page view | 0 (n/a) | 0 (n/a)"
    assert lines[3] == "signup | 0 (n/a) | 0 (n/a)"
    # The leaderboard does not consult eligibility.
    assert "organic | a | 2 | 1 | 1 | 0" in lines
    assert metrics["organic", "funnel:signup"] == 0


def test_direct_leaf_empty_week():
    metrics = {}
    lines, failures = events_report_funnel.funnel_lines(
        [], _actor, real_eligible, metrics
    )
    assert len(lines) == 11
    assert lines[0] == "page view | 0 (n/a) | 0 (n/a)"
    assert failures == {}
    assert metrics["organic", "funnel:paid pilot"] == 0


def _seeded_conn(tmp_path):
    import store
    from events_record import record

    db = str(tmp_path / "probe.db")
    store.init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    record(
        conn,
        "checker_page_view",
        {"template_slug": "shopify-products"},
        source="organic",
        occurred_at="2026-12-21T10:00:00+00:00",
    )
    record(
        conn,
        "signup_completed",
        {},
        source="organic",
        occurred_at="2026-12-21T12:00:00+00:00",
        user_id=7,
    )
    record(
        conn,
        "checker_run_failed",
        {"failure_class": "missing_columns"},
        source="organic",
        occurred_at="2026-12-21T10:07:00+00:00",
    )
    conn.commit()
    return conn


def test_report_round_trip_section(tmp_path):
    conn = _seeded_conn(tmp_path)
    text = events_report.report(conn, week="2026-12-21", save_snapshot=True)
    assert "signup | 1 (n/a) | 0 (n/a)" in text
    assert "organic | shopify-products | 1 | 0 | 0 | 0" in text
    assert "organic | unknown | 0 | 0 | 0 | 1" in text
    rows = conn.execute(
        "SELECT source, metric, value FROM measurement_weekly_aggregates "
        "WHERE metric LIKE 'funnel:%' OR metric LIKE 'failure:%'"
    ).fetchall()
    by_key = {(r[0], r[1]): r[2] for r in rows}
    assert by_key["organic", "funnel:signup"] == 1
    assert by_key["pilot", "funnel:signup"] == 0
    total_failures = sum(v for (s, m), v in by_key.items() if m.startswith("failure:"))
    assert total_failures == 1


def test_patch_on_events_report_governs_report(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    seen = {}

    def fake(current, actor, eligible, metrics):
        seen["n"] = len(current)
        metrics["organic", "funnel:signup"] = 42
        return ["FAKE FUNNEL SECTION"], {"zzz": 5}

    monkeypatch.setattr(events_report, "funnel_lines", fake)
    text = events_report.report(conn, week="2026-12-21")
    assert "FAKE FUNNEL SECTION" in text
    assert 'Checker failures: {"zzz": 5}' in text
    assert seen["n"] == 3


def test_patch_on_leaf_does_not_govern_report(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    monkeypatch.setattr(
        events_report_funnel, "funnel_lines", lambda *a: (["FAKE"], {})
    )
    text = events_report.report(conn, week="2026-12-21")
    assert "FAKE" not in text
    assert "signup | 1 (n/a) | 0 (n/a)" in text


def test_report_passes_its_own_eligible_binding(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    monkeypatch.setattr(events_report, "eligible", lambda e, types: False)
    text = events_report.report(conn, week="2026-12-21")
    assert "signup | 0 (n/a) | 0 (n/a)" in text
    # The leaderboard never consulted eligibility.
    assert "organic | unknown | 0 | 0 | 0 | 1" in text
