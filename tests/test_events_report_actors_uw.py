"""Track UW pins: actor stitching extracted into events_report_actors.

Pins cover the re-export identity at every hop, the module
homes, leaf isolation in a subprocess, pickle by the leaf path
at protocol 2, the link loading round trips (first link in
time order wins, links at or after the window end excluded,
rows missing either side excluded), the actor naming battery,
a seeded report round trip, and the patch asymmetry in both
directions (a patch on the events_report bindings governs
report; a patch on the leaf attributes does not rebind
events_report).
"""

import pickle
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import events_report
import events_report_actors
import store
from events_report_actors import load_links, make_actor

ROOT = Path(__file__).resolve().parent.parent


def test_reexport_identity():
    assert events_report.load_links is load_links
    assert events_report.make_actor is make_actor
    assert events_report.load_links is events_report_actors.load_links
    assert events_report.make_actor is events_report_actors.make_actor


def test_module_homes():
    assert load_links.__module__ == "events_report_actors"
    assert make_actor.__module__ == "events_report_actors"
    assert events_report.report.__module__ == "events_report"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import events_report_actors\n"
        "assert 'events_report' not in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
        "print('isolated')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert "isolated" in out.stdout


def test_pickle_by_leaf_path_protocol_2():
    for fn in (load_links, make_actor):
        restored = pickle.loads(pickle.dumps(fn, protocol=2))
        assert restored is fn


def _links_conn(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE measurement_events"
        " (id INTEGER PRIMARY KEY, anon_id_hash TEXT, user_id INTEGER,"
        " occurred_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO measurement_events (anon_id_hash, user_id, occurred_at)"
        " VALUES (?,?,?)",
        rows,
    )
    return conn


def test_load_links_first_link_in_time_order_wins():
    conn = _links_conn(
        [
            ("h1", 8, "2026-12-22T11:00:00+00:00"),
            ("h1", 7, "2026-12-22T10:00:00+00:00"),
            ("h2", 9, "2026-12-23T09:00:00+00:00"),
        ]
    )
    links = load_links(conn, date(2026, 12, 28))
    assert links == {"h1": 7, "h2": 9}


def test_load_links_excludes_end_and_missing_sides():
    conn = _links_conn(
        [
            ("h1", 7, "2026-12-22T10:00:00+00:00"),
            ("h2", 9, "2026-12-28T00:00:00+00:00"),
            ("h3", None, "2026-12-22T10:00:00+00:00"),
            (None, 5, "2026-12-22T10:00:00+00:00"),
        ]
    )
    links = load_links(conn, date(2026, 12, 28))
    assert links == {"h1": 7}


def test_load_links_empty():
    conn = _links_conn([])
    assert load_links(conn, date(2026, 12, 28)) == {}


def _event(user_id=None, anon_id_hash=None, pilot_id=None):
    return {
        "user_id": user_id,
        "anon_id_hash": anon_id_hash,
        "pilot_id": pilot_id,
    }


def test_actor_naming_battery():
    actor = make_actor({"h1": 7})
    assert actor(_event(user_id=5, anon_id_hash="h1")) == ("user", 5)
    assert actor(_event(anon_id_hash="h1")) == ("user", 7)
    assert actor(_event(anon_id_hash="h2")) == ("anon", "h2")
    assert actor(_event(pilot_id="p1")) == ("pilot", "p1")
    assert actor(_event()) is None


def test_actor_falsy_user_id_falls_through_verbatim():
    actor = make_actor({})
    assert actor(_event(user_id=0, anon_id_hash="h9")) == ("anon", "h9")


def test_make_actor_closures_are_independent():
    a1 = make_actor({"h": 1})
    a2 = make_actor({"h": 2})
    assert a1(_event(anon_id_hash="h")) == ("user", 1)
    assert a2(_event(anon_id_hash="h")) == ("user", 2)


def _seeded_db(tmp_path):
    db = str(tmp_path / "uw.db")
    store.init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = [
        ("landing_view", "organic", "anonA", None, None,
         "2026-12-21T10:00:00+00:00", "{}"),
        ("signup_completed", "organic", "anonA", 7, None,
         "2026-12-22T10:00:00+00:00", "{}"),
        ("checker_page_view", "organic", None, 7, None,
         "2026-12-22T12:00:00+00:00", '{"template_slug": "shopify"}'),
        ("checker_run_failed", "pilot", None, None, "pilot-1",
         "2026-12-22T13:00:00+00:00", '{"failure_class": "timeout"}'),
    ]
    conn.executemany(
        "INSERT INTO measurement_events"
        " (event_type, source, anon_id_hash, user_id, pilot_id,"
        " occurred_at, properties_json) VALUES (?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    return conn


def test_report_round_trip_with_stitching(tmp_path):
    conn = _seeded_db(tmp_path)
    out = events_report.report(conn, week="2026-12-21")
    lines = out.splitlines()
    assert lines[0] == (
        "DataWatch weekly measurement: 2026-12-21 to 2026-12-28"
        " (UTC, end exclusive)"
    )
    assert "signups: 1 | 0 | +1" in lines
    assert "page view | 1 (n/a) | 0 (n/a)" in lines


def test_patch_on_events_report_load_links_governs_report(
    tmp_path, monkeypatch
):
    conn = _seeded_db(tmp_path)
    captured = {}

    def fake_headline(current, prior, actor, eligible):
        captured["actor"] = actor
        return [], {}

    monkeypatch.setattr(events_report, "headline_lines", fake_headline)
    monkeypatch.setattr(
        events_report, "load_links", lambda conn, end: {"anonA": 999}
    )
    events_report.report(conn, week="2026-12-21")
    actor = captured["actor"]
    assert actor(_event(anon_id_hash="anonA")) == ("user", 999)


def test_patch_on_leaf_load_links_does_not_govern_report(
    tmp_path, monkeypatch
):
    conn = _seeded_db(tmp_path)
    captured = {}

    def fake_headline(current, prior, actor, eligible):
        captured["actor"] = actor
        return [], {}

    monkeypatch.setattr(events_report, "headline_lines", fake_headline)
    monkeypatch.setattr(
        events_report_actors, "load_links", lambda conn, end: {"anonA": 999}
    )
    events_report.report(conn, week="2026-12-21")
    actor = captured["actor"]
    assert actor(_event(anon_id_hash="anonA")) == ("user", 7)


def test_patch_on_events_report_make_actor_governs_report(
    tmp_path, monkeypatch
):
    conn = _seeded_db(tmp_path)
    captured = {}
    sentinel = lambda e: ("user", 4242)  # noqa: E731

    def fake_headline(current, prior, actor, eligible):
        captured["actor"] = actor
        return [], {}

    monkeypatch.setattr(events_report, "headline_lines", fake_headline)
    monkeypatch.setattr(events_report, "make_actor", lambda links: sentinel)
    events_report.report(conn, week="2026-12-21")
    assert captured["actor"] is sentinel
