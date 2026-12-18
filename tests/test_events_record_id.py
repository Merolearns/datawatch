"""Track ID pins: measurement recording and hooks live in events_record."""

import subprocess
import sys

import pytest

import events
import events_record
import store

MOVED = [
    "context",
    "record",
    "isolated",
    "result_properties",
    "contract_saved",
    "contract_run",
]


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "id.db")
    store.init_db(path)
    return path


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(events, name) is getattr(events_record, name), name


def test_leaf_imports_without_events():
    code = (
        "import sys, events_record; "
        "assert 'events' not in sys.modules; "
        "print(events_record.record.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "events_record"


def test_record_and_isolated_round_trip(db):
    store.create_user(db, "id-owner", "not-a-real-hash")
    token = events_record.context.set({"source": "pilot"})
    try:
        with events.connect(db) as conn:
            row_id = events_record.record(
                conn, "checker_run_completed", {"file_type": "csv"}
            )
            assert row_id
            with events_record.isolated(conn):
                raise RuntimeError("measurement failure stays isolated")
            conn.commit()
            rows = conn.execute(
                "SELECT event_type, source FROM measurement_events"
            ).fetchall()
            assert [(r[0], r[1]) for r in rows] == [
                ("checker_run_completed", "pilot")
            ]
    finally:
        events_record.context.reset(token)
    assert events.context.get() == {}


def test_contract_hooks_round_trip(db):
    uid = store.create_user(db, "id-hooks", "not-a-real-hash")
    did = store.create_dataset(db, uid, "contract", {"columns": []})
    result = {"total_rows": 3, "violations": [], "score": 100}
    assert events_record.result_properties(result)["score_bucket"] == "100"
    with events.connect(db) as conn:
        events_record.contract_run(
            conn, did, result, "manual", "2026-12-17T12:00:00+00:00"
        )
        conn.commit()
        kinds = [
            r[0]
            for r in conn.execute(
                "SELECT event_type FROM measurement_events ORDER BY id"
            )
        ]
        assert "contract_saved" in kinds
        assert "contract_run" in kinds
        count = conn.execute(
            "SELECT measurement_delivery_count FROM datasets WHERE id=?", (did,)
        ).fetchone()[0]
        assert count == 1
