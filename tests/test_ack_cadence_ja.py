"""Track JA: cadence windows extracted from ack_core.

ack_cadence is the canonical home; ack_core, acks, and store
re-export every name identically so callers are unchanged.
"""

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone

import ack_cadence
import ack_core
import acks
import store

NAMES = [
    "ACK_BACKFILL_PROVISIONAL_DAYS",
    "ACK_REVIEW_DEADLINE_DAYS",
    "ACK_REVIEW_WARNING_DAYS",
    "ACK_PROVISIONAL_MAX_DAYS",
    "ACK_REVIEW_MAX_DAYS",
    "ACK_CADENCE_HEADROOM_DAYS",
    "MAX_EXPECTED_INTERVAL_DAYS",
    "ack_window_days",
    "dataset_delivery_interval_days",
    "ack_cadence_windows",
    "cadence_basis_snapshot",
    "_parse_cadence_basis",
]


def test_identity_across_modules():
    for name in NAMES:
        leaf = getattr(ack_cadence, name)
        assert leaf is getattr(ack_core, name), name
        assert leaf is getattr(acks, name), name
        assert leaf is getattr(store, name), name
    assert ack_cadence.ACK_BACKFILL_PROVISIONAL_DAYS == 14
    assert ack_cadence.ACK_REVIEW_DEADLINE_DAYS == 30
    assert ack_cadence.ACK_REVIEW_WARNING_DAYS == 7
    assert ack_cadence.ACK_PROVISIONAL_MAX_DAYS == 120
    assert ack_cadence.ACK_REVIEW_MAX_DAYS == 180
    assert ack_cadence.ACK_CADENCE_HEADROOM_DAYS == 3
    assert ack_cadence.MAX_EXPECTED_INTERVAL_DAYS == 365


def test_leaf_imports_without_ack_core():
    code = (
        "import sys; import ack_cadence; "
        "assert 'ack_core' not in sys.modules; "
        "assert 'acks' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run(
        [sys.executable, "-c", code], check=True,
        capture_output=True, text=True,
    )


def test_window_snapshot_parse_round_trip():
    assert ack_cadence.ack_window_days(None, 14, 120) == 14
    assert ack_cadence.ack_window_days(7, 14, 120) == 17
    assert ack_cadence.ack_window_days(90, 30, 180) == 180
    windows = {
        "interval_days": 30.0, "basis": "history",
        "provisional_days": 63, "review_days": 63,
    }
    snap = ack_cadence.cadence_basis_snapshot(
        windows, "provisional",
        now=datetime(2026, 12, 17, tzinfo=timezone.utc),
    )
    assert snap["basis"] == "history"
    assert snap["window_days"] == 63
    assert snap["capped"] is False
    assert snap["floored"] is False
    assert ack_cadence._parse_cadence_basis(
        json.dumps(snap)) == snap
    assert ack_cadence._parse_cadence_basis(snap) is snap
    assert ack_cadence._parse_cadence_basis("nope") is None
    assert ack_cadence._parse_cadence_basis(None) is None


def test_interval_and_windows_round_trip(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    conn = sqlite3.connect(db)
    for created in (
        "2026-11-01T00:00:00+00:00",
        "2026-11-08T00:00:00+00:00",
        "2026-11-15T00:00:00+00:00",
    ):
        conn.execute(
            "INSERT INTO runs (dataset_id, filename, score,"
            " errors, warnings, total_rows, checks_run,"
            " column_stats_json, created_at, source)"
            " VALUES (1, 'f.csv', 100, 0, 0, 5, 5, '{}', ?,"
            " 'manual')",
            (created,),
        )
    conn.commit()
    conn.close()
    interval, basis = ack_cadence.dataset_delivery_interval_days(
        db, 1)
    assert interval == 7
    assert basis == "history"
    windows = ack_cadence.ack_cadence_windows(db, 1)
    assert windows["provisional_days"] == 17
    assert windows["review_days"] == 30
    assert windows["floored"] is False
    empty = ack_cadence.ack_cadence_windows(db, 999)
    assert empty["interval_days"] is None
    assert empty["provisional_days"] == 14
    assert empty["review_days"] == 30
    assert empty["floored"] is True
