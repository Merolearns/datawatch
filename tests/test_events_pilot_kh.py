"""Track KH pins: pilot record upserts live in events_pilot."""

import subprocess
import sys

import pytest

import events
import events_pilot
import store


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "kh.db")
    store.init_db(path)
    return path


def test_moved_name_identical():
    assert events.pilot_upsert is events_pilot.pilot_upsert
    assert events_pilot.STAGES is events.STAGES
    assert events_pilot.record is events.record
    assert events_pilot.now is events.now
    assert events_pilot.amount_bucket is events.amount_bucket


def test_leaf_imports_without_events():
    code = (
        "import sys, events_pilot; "
        "assert 'events' not in sys.modules; "
        "assert 'store' not in sys.modules; "
        "print(events_pilot.pilot_upsert.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "events_pilot"


def test_pilot_upsert_round_trip(db):
    uid = store.create_user(db, "kh-owner", "not-a-real-hash")
    with events.connect(db) as conn:
        pid = events_pilot.pilot_upsert(
            conn,
            user_id=uid,
            label="KH pilot",
            stage="activated",
            stated_price_cents=2900,
            paid_amount_cents=2900,
        )
        again = events.pilot_upsert(
            conn, user_id=uid, label="KH pilot renamed", stage="priced"
        )
        conn.commit()
        row = conn.execute(
            "SELECT label, stage, paid_started_at FROM pilot_records WHERE id=?",
            (pid,),
        ).fetchone()
        kinds = [
            r[0]
            for r in conn.execute(
                "SELECT event_type FROM measurement_events WHERE pilot_id=?"
                " ORDER BY id",
                (pid,),
            )
        ]
    assert again == pid
    assert row["label"] == "KH pilot renamed"
    assert row["stage"] == "priced"
    assert row["paid_started_at"] is not None
    assert kinds == ["pilot_stage_changed", "price_stated", "paid_pilot_started",
                     "pilot_stage_changed"]


def test_pilot_upsert_validation_and_unlinked(db):
    with events.connect(db) as conn:
        with pytest.raises(ValueError):
            events_pilot.pilot_upsert(conn, label="Pilot", stage="invalid")
        with pytest.raises(ValueError):
            events_pilot.pilot_upsert(conn, label="Pilot", price_response="stated")
        with pytest.raises(ValueError):
            events_pilot.pilot_upsert(conn, label="Pilot", user_id=999999)
        first = events_pilot.pilot_upsert(conn, label="Unlinked KH")
        second = events_pilot.pilot_upsert(
            conn, label="Unlinked KH", stage="activated"
        )
        conn.commit()
    assert first == second
