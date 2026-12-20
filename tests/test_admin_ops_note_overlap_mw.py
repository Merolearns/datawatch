"""Track MW pins: ops note overlap section extracted, note unchanged."""

import pickle
import subprocess
import sys

import admin_ops_note
import admin_ops_note_overlap as leaf
import admin_ops_note_sections as sections
import store
from app import create_app


def test_moved_name_identical():
    assert leaf._overlap_lines is sections._overlap_lines
    assert sections._overlap_lines is admin_ops_note._overlap_lines


def test_leaf_imports_without_resident():
    code = (
        "import sys; import admin_ops_note_overlap; "
        "assert 'admin_ops_note_sections' not in sys.modules; "
        "assert 'admin_ops_note' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(leaf._overlap_lines)) is \
        leaf._overlap_lines


def test_old_path_pickle_resolves_through_reexport():
    original = leaf._overlap_lines.__module__
    try:
        leaf._overlap_lines.__module__ = "admin_ops_note_sections"
        payload = pickle.dumps(leaf._overlap_lines)
    finally:
        leaf._overlap_lines.__module__ = original
    assert pickle.loads(payload) is leaf._overlap_lines


def test_overlap_lines_fresh_db_round_trip(tmp_path):
    db_path = str(tmp_path / "mw.db")
    create_app(db_path)
    lines = leaf._overlap_lines(db_path)
    assert lines == [
        "Webhook signing rotation overlaps: counts "
        "unavailable; the signing table is missing, "
        "which needs operator attention."]


def test_overlap_lines_recorded_round_trip(monkeypatch):
    status = {
        "active": 2,
        "expired_pending": 1,
        "oldest_expired_age_seconds": 7200,
        "oldest_expired_until": "2026-12-19T10:00:00Z",
        "last_purge_at": "2026-12-19T09:00:00Z",
        "last_purge_count": 1,
        "last_purge_age_seconds": 3600,
        "in_progress": False,
        "run_started_at": "2026-12-19T08:00:00Z",
        "run_purged": 0,
        "run_batches": 0,
        "run_retries": 0,
        "max_retries": 3,
        "interrupted": False,
        "retries_exhausted": False,
        "stuck": False,
        "missed_by_purge": False,
        "heartbeat_stale": False,
        "degraded_time": False,
        "no_expiry": 0,
    }
    monkeypatch.setattr(
        store, "signing_overlap_purge_status",
        lambda db_path: status)
    lines = leaf._overlap_lines("unused.db")
    assert lines[0].startswith(
        "Webhook signing rotation overlaps: 2 active, "
        "1 expired awaiting the daily purge (oldest "
        "expired 2 hours ago, at 2026-12-19 10:00 UTC).")
    assert lines[0].endswith("No action needed.")
    assert lines[1] == (
        "Webhook signing overlap purge: last completed "
        "2026-12-19 09:00 UTC and removed 1 expired "
        "secret.")
    assert len(lines) == 2


def test_overlap_lines_unavailable_round_trip(monkeypatch):
    monkeypatch.setattr(
        store, "signing_overlap_purge_status",
        lambda db_path: None)
    lines = leaf._overlap_lines("unused.db")
    assert lines == [
        "Webhook signing rotation overlaps: counts "
        "unavailable; the signing table is missing, "
        "which needs operator attention."]
