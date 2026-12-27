"""Pins for the events_report_eligible leaf (track UU).

The eligibility predicate moved out of events_report.report
into events_report_eligible.eligible. These pins hold the
identity chain, the module home, the leaf isolation, the
pickle path, the predicate's exact accept and refuse outcomes,
and a full report round trip on a seeded database.
"""

import json
import pickle
import sqlite3
import subprocess
import sys

import events_report
import events_report_eligible
import store
from events_report import report
from events_report_eligible import eligible


def _event(event_type, props=None):
    return {"event_type": event_type, "props": props or {}}


def test_reexport_identity():
    assert events_report.eligible is events_report_eligible.eligible
    assert events_report.eligible is eligible


def test_module_homes():
    assert eligible.__module__ == "events_report_eligible"
    assert report.__module__ == "events_report"


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import events_report_eligible\n"
        "assert 'events_report' not in sys.modules\n"
        "assert 'events' not in sys.modules\n"
        "assert events_report_eligible.eligible.__module__"
        " == 'events_report_eligible'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_protocol_2():
    restored = pickle.loads(pickle.dumps(eligible, protocol=2))
    assert restored is eligible


def test_plain_type_membership():
    assert eligible(_event("signup_completed"), ("signup_completed",)) is True
    assert eligible(_event("signup_completed"), ("contract_saved",)) is False
    assert eligible(_event("contract_run"), {"contract_run", "contract_repeat_3"}) is True


def test_first_contract_only_counts_when_first():
    types = ("contract_saved",)
    assert eligible(_event("contract_saved", {"is_first_contract": True}), types) is True
    assert eligible(_event("contract_saved", {"is_first_contract": False}), types) is False
    # The predicate returns the stored value itself, not a coerced
    # boolean: a missing prop comes back as None (falsy, so refused).
    assert eligible(_event("contract_saved", {}), types) is None
    # A stored 0 likewise comes back as 0 (falsy, so refused).
    assert eligible(_event("contract_saved", {"is_first_contract": 0}), types) == 0


def test_price_counts_only_when_stated():
    types = ("price_stated",)
    assert eligible(_event("price_stated", {"response": "stated"}), types) is True
    assert eligible(_event("price_stated", {"response": "no"}), types) is False
    assert eligible(_event("price_stated", {"response": "maybe"}), types) is False
    assert eligible(_event("price_stated", {}), types) is False


def test_guards_apply_only_to_their_own_types():
    # A contract_saved event asked about a price step is refused by
    # membership alone; a price event with a stated response does not
    # leak into the contract step either.
    assert eligible(
        _event("contract_saved", {"is_first_contract": True}), ("price_stated",)
    ) is False
    assert eligible(
        _event("price_stated", {"response": "stated"}), ("contract_saved",)
    ) is False
    # Other types carry no extra guard: props are ignored.
    assert eligible(
        _event("contract_repeat_3", {"response": "no", "is_first_contract": False}),
        ("contract_repeat_3",),
    ) is True


def _seeded_conn(tmp_path):
    db_path = str(tmp_path / "uu.db")
    store.init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    events = [
        ("2026-12-22T10:00:00+00:00", "contract_saved", "organic", 7, None, None, {"is_first_contract": True}),
        ("2026-12-22T11:00:00+00:00", "contract_saved", "organic", 7, None, None, {"is_first_contract": False}),
        ("2026-12-22T12:00:00+00:00", "contract_saved", "pilot", None, None, "p1", {}),
        ("2026-12-22T13:00:00+00:00", "price_stated", "pilot", None, None, "p1", {"response": "stated"}),
        ("2026-12-22T14:00:00+00:00", "price_stated", "pilot", None, None, "p1", {"response": "no"}),
        ("2026-12-22T15:00:00+00:00", "price_stated", "organic", None, "a1", None, {"response": "maybe"}),
        ("2026-12-22T16:00:00+00:00", "signup_completed", "organic", None, "a1", None, {}),
        ("2026-12-15T10:00:00+00:00", "contract_saved", "organic", 7, None, None, {"is_first_contract": True}),
        ("2026-12-15T11:00:00+00:00", "price_stated", "pilot", None, None, "p1", {"response": "stated"}),
    ]
    for occurred, typ, source, uid, anon, pilot, props in events:
        conn.execute(
            "INSERT INTO measurement_events"
            " (occurred_at, event_type, source, user_id, anon_id_hash, pilot_id, properties_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (occurred, typ, source, uid, anon, pilot, json.dumps(props)),
        )
    conn.commit()
    return conn


def test_report_round_trip_counts_only_eligible_events(tmp_path):
    conn = _seeded_conn(tmp_path)
    text = report(conn, "2026-12-21")
    # Three contract_saved events this week, only the first counts.
    assert "first contracts: 1 | 1 | +0" in text
    # Three price_stated events this week, only the stated one counts.
    assert "stated prices: 1 | 1 | +0" in text
    # The funnel pass uses the same predicate.
    assert "first contract | 1 (100.0%) | 0 (n/a)" in text
    assert "price stated | 0 (n/a) | 1 (n/a)" in text


def test_report_resolves_eligible_through_events_report_binding(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    monkeypatch.setattr(events_report, "eligible", lambda e, types: False)
    text = report(conn, "2026-12-21")
    assert "first contracts: 0 | 0 | +0" in text
    assert "stated prices: 0 | 0 | +0" in text


def test_leaf_rebind_does_not_govern_report(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    monkeypatch.setattr(events_report_eligible, "eligible", lambda e, types: False)
    text = report(conn, "2026-12-21")
    assert "first contracts: 1 | 1 | +0" in text
    assert "stated prices: 1 | 1 | +0" in text


def test_report_passes_its_binding_to_headline_section(tmp_path, monkeypatch):
    conn = _seeded_conn(tmp_path)
    captured = {}

    def fake_headline_lines(current, prior, actor, eligible_arg):
        captured["eligible"] = eligible_arg
        return [], {}

    monkeypatch.setattr(events_report, "headline_lines", fake_headline_lines)
    report(conn, "2026-12-21")
    assert captured["eligible"] is events_report.eligible
    assert captured["eligible"] is eligible
