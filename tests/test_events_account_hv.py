"""Track HV pins: measurement account lifecycle lives in events_account."""

import subprocess
import sys

import pytest

import events
import events_account
import store

MOVED = ["anonymize_account", "export", "prune", "set_source"]


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "hv.db")
    store.init_db(path)
    return path


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(events, name) is getattr(events_account, name), name


def test_leaf_imports_without_events():
    code = (
        "import sys, events_account; "
        "assert 'events' not in sys.modules; "
        "print(events_account.export.__module__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "events_account"


def test_export_and_set_source_round_trip(db):
    uid = store.create_user(db, "hv-owner", "not-a-real-hash")
    with events.connect(db) as conn:
        events.record(conn, "checker_run_completed", {"file_type": "csv"},
                      user_id=uid)
        conn.commit()
        rows, pilot, total = events_account.export(conn, uid)
        assert total == 1
        assert pilot is None
        assert rows[0]["event_type"] == "checker_run_completed"
        assert rows[0]["properties"] == {"file_type": "csv"}
        events_account.set_source(conn, uid, "pilot", backfill=True)
        conn.commit()
        source = conn.execute(
            "SELECT measurement_source FROM users WHERE id=?", (uid,)
        ).fetchone()[0]
        assert source == "pilot"
        with pytest.raises(ValueError):
            events_account.set_source(conn, uid, "not-a-source")


def test_anonymize_and_prune_round_trip(db):
    uid = store.create_user(db, "hv-gone", "not-a-real-hash")
    with events.connect(db) as conn:
        events.record(conn, "checker_run_completed", {"file_type": "csv"},
                      user_id=uid, anon_id_hash="a" * 64,
                      occurred_at="2020-01-01T00:00:00+00:00")
        events.record(conn, "checker_run_completed", {"file_type": "csv"},
                      user_id=uid)
        conn.commit()
        events_account.anonymize_account(conn, uid)
        conn.commit()
        linked = conn.execute(
            "SELECT count(*) FROM measurement_events WHERE user_id=?", (uid,)
        ).fetchone()[0]
        assert linked == 0
        removed = events_account.prune(conn, "2028-02-01T00:00:00+00:00")
        conn.commit()
        assert removed >= 1
        remaining = conn.execute(
            "SELECT count(*) FROM measurement_events"
        ).fetchone()[0]
        assert remaining == 0
