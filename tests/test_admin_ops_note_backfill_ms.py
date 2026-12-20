"""Track MS pins: ops note backfill section extracted, note unchanged."""

import pickle
import subprocess
import sys

import admin_ops_note
import admin_ops_note_backfill as leaf
import admin_ops_note_sections as sections
import monitor
from app import create_app


def test_moved_name_identical():
    assert leaf._backfill_lines is sections._backfill_lines
    assert sections._backfill_lines is admin_ops_note._backfill_lines


def test_leaf_imports_without_resident():
    code = (
        "import sys; import admin_ops_note_backfill; "
        "assert 'admin_ops_note_sections' not in sys.modules; "
        "assert 'admin_ops_note' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(leaf._backfill_lines)) is \
        leaf._backfill_lines


def test_backfill_lines_none_recorded_round_trip(tmp_path):
    db_path = str(tmp_path / "ms.db")
    create_app(db_path)
    lines = leaf._backfill_lines(db_path)
    assert lines == [
        "Webhook hourly-cap backfill: none recorded. "
        "Admissions granted while the database is "
        "unreachable are written back into the persisted "
        "hourly caps on recovery and noted here."]


def test_backfill_lines_recorded_round_trip(monkeypatch):
    latest = (3, "2026-12-19T10:30:00Z", 1, 5, 7)
    history = [
        latest,
        (2, "2026-12-18T09:00:00Z", 0),
    ]
    monkeypatch.setattr(
        monitor, "last_webhook_backfill", lambda db_path: latest)
    monkeypatch.setattr(
        monitor, "webhook_backfill_history",
        lambda db_path: history)
    lines = leaf._backfill_lines("unused.db")
    assert lines[0].startswith(
        "Webhook hourly-cap backfill: 3 fallback admissions "
        "written back at 2026-12-19 10:30 UTC;")
    assert lines[0].endswith(
        "1 older fallback admission had already aged out of "
        "the hour and were not written back.")
    assert lines[1] == (
        "Earlier backfill: 2 fallback admissions written back "
        "at 2026-12-18 09:00 UTC.")
    assert lines[2] == (
        "Backfill recorded total: 5 backfill events, 7 "
        "fallback admissions written back in total since "
        "tracking began; events pruned before then are not "
        "counted. The list above shows the last ten events.")
    assert len(lines) == 3
