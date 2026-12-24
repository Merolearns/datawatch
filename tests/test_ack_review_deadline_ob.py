"""Track OB pins: the review deadline lifecycle slice.

The snapshot history writer and the forced-review deadline
set, alert marking, and clear operations moved from
ack_review.py into ack_review_deadline.py. ack_review
re-exports every moved name, so the whole chain
(ack_lifecycle, acks, store) is unchanged. Patch the moved
names in ack_review_deadline, the canonical home.
"""

import pickle
import sqlite3
import subprocess
import sys

import ack_lifecycle
import ack_review
import ack_review_deadline
import acks
import store
import store_init

MOVED = (
    "_record_snapshot_history",
    "set_ack_review_deadline",
    "mark_ack_review_alerted",
    "clear_ack_review_deadline",
)

FUTURE = "2999-01-01T00:00:00+00:00"


def test_moved_names_identical_across_chain():
    for name in MOVED:
        leaf = getattr(ack_review_deadline, name)
        assert getattr(ack_review, name) is leaf
        assert getattr(ack_lifecycle, name) is leaf
        assert getattr(acks, name) is leaf
        assert getattr(store, name) is leaf


def test_leaf_isolation():
    code = (
        "import ack_review_deadline, sys\n"
        "assert 'ack_review' not in sys.modules\n"
        "assert 'ack_lifecycle' not in sys.modules\n"
        "assert 'acks' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    for name in MOVED:
        func = getattr(ack_review_deadline, name)
        assert pickle.loads(pickle.dumps(func)) is func


def test_old_path_pickle_resolves_through_reexport():
    for name in MOVED:
        payload = f"cack_review\n{name}\n.".encode()
        assert pickle.loads(payload) is getattr(
            ack_review_deadline, name
        )


def _seeded_db(tmp_path):
    db_path = str(tmp_path / "acks.db")
    store_init.init_db(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO warning_acknowledgements"
        " (id, dataset_id, column_name, rule, scope, created_at)"
        " VALUES (1, 1, 'amount', 'max', 'column',"
        " '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    conn.close()
    return db_path


def _ack_dict():
    return {
        "id": 1,
        "user_id": 1,
        "workspace_id": 1,
        "dataset_id": 1,
        "scope": "column",
    }


def test_deadline_round_trip(tmp_path):
    db_path = _seeded_db(tmp_path)
    basis = {
        "basis": "scheduled_only",
        "window_days": 30,
        "acknowledged_value": "must-not-be-stored",
    }
    # Set once, with the cadence basis snapshot behind it.
    assert ack_review_deadline.set_ack_review_deadline(
        db_path, 1, FUTURE, basis
    )
    # A second set is refused: the deadline is stamped once.
    assert not ack_review_deadline.set_ack_review_deadline(
        db_path, 1, FUTURE, basis
    )
    # Alert marking is exactly once per kind.
    assert ack_review_deadline.mark_ack_review_alerted(
        db_path, _ack_dict(), "review_warned"
    )
    assert not ack_review_deadline.mark_ack_review_alerted(
        db_path, _ack_dict(), "review_warned"
    )
    assert ack_review_deadline.mark_ack_review_alerted(
        db_path, _ack_dict(), "review_paused"
    )
    # Clear works while the deadline is in the future, once.
    assert ack_review_deadline.clear_ack_review_deadline(
        db_path, _ack_dict()
    )
    assert not ack_review_deadline.clear_ack_review_deadline(
        db_path, _ack_dict()
    )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT review_deadline_at FROM warning_acknowledgements"
        " WHERE id = 1"
    ).fetchone()
    assert row["review_deadline_at"] is None
    history = conn.execute(
        "SELECT kind, event, basis_json"
        " FROM ack_snapshot_history ORDER BY id"
    ).fetchall()
    audit_events = {
        row["event_type"]
        for row in conn.execute(
            "SELECT event_type FROM audit_log"
            " WHERE dataset_id = 1"
        ).fetchall()
    }
    conn.close()
    # The pause and the clear are audited; the warning is an
    # alert only and writes no audit row.
    assert "warning_acknowledgement_review_paused" in audit_events
    assert (
        "warning_acknowledgement_review_deadline_cleared"
        in audit_events
    )
    assert [h["event"] for h in history] == [
        "review_deadline_set",
        "review_deadline_cleared",
    ]
    # History stores counts and dates only: the basis snapshot
    # is allowlisted, so the seeded extra key never lands.
    for entry in history:
        assert entry["kind"] == "review"
        assert "must-not-be-stored" not in (
            entry["basis_json"] or ""
        )
        assert "acknowledged_value" not in (
            entry["basis_json"] or ""
        )


def test_round_trip_through_store_chain(tmp_path):
    db_path = _seeded_db(tmp_path)
    assert store.set_ack_review_deadline(db_path, 1, FUTURE)
    assert store.mark_ack_review_alerted(
        db_path, _ack_dict(), "review_warned"
    )
    assert store.clear_ack_review_deadline(db_path, _ack_dict())
