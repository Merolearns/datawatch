"""Track MO pins: ops note backup section extracted, note unchanged."""

import json
import pickle
import subprocess
import sys

import admin_ops_note
import admin_ops_note_backup as leaf
import admin_ops_note_sections as sections
import timeutil


def test_moved_name_identical():
    assert leaf._backup_lines is sections._backup_lines
    assert sections._backup_lines is admin_ops_note._backup_lines


def test_leaf_imports_without_resident():
    code = (
        "import sys; import admin_ops_note_backup; "
        "assert 'admin_ops_note_sections' not in sys.modules; "
        "assert 'admin_ops_note' not in sys.modules; "
        "assert 'store' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path():
    assert pickle.loads(pickle.dumps(leaf._backup_lines)) is \
        leaf._backup_lines


def _stamp(hours_ago):
    moment = timeutil.utc_now()
    if hours_ago:
        import datetime
        moment = moment - datetime.timedelta(hours=hours_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_backup_lines_no_status_path(monkeypatch):
    monkeypatch.delenv("DATAWATCH_BACKUP_STATUS_PATH", raising=False)
    lines = leaf._backup_lines()
    assert lines[0] == (
        "Backups: last local snapshot not recorded; "
        "last encrypted off-host copy not recorded.")
    assert any("no encrypted off-host backup" in line
               for line in lines)
    assert any(line.startswith("Backup job: no run recorded yet.")
               for line in lines)


def test_backup_lines_fresh_status_round_trip(tmp_path, monkeypatch):
    status = {
        "last_local_at": _stamp(1),
        "last_offhost_at": _stamp(1),
        "last_run_at": _stamp(1),
        "last_result": "ok",
    }
    path = tmp_path / "status.json"
    path.write_text(json.dumps(status), encoding="utf-8")
    monkeypatch.setenv("DATAWATCH_BACKUP_STATUS_PATH", str(path))
    lines = leaf._backup_lines()
    assert lines[0].startswith("Backups: last local snapshot ")
    assert lines[0].endswith(" UTC.")
    assert not any(line.startswith("Warning:") for line in lines)
    assert any(line.startswith("Backup job: last run ")
               and line.endswith(", result ok.") for line in lines)


def test_backup_lines_failed_run_round_trip(tmp_path, monkeypatch):
    status = {
        "last_local_at": _stamp(50),
        "last_offhost_at": _stamp(50),
        "last_run_at": _stamp(50),
        "last_result": "failed",
        "last_error_stage": "push",
    }
    path = tmp_path / "status.json"
    path.write_text(json.dumps(status), encoding="utf-8")
    monkeypatch.setenv("DATAWATCH_BACKUP_STATUS_PATH", str(path))
    lines = leaf._backup_lines()
    assert any("last encrypted off-host" in line
               and "over 36 hours old" in line for line in lines)
    assert any("last backup job run" in line
               and "over 36 hours old" in line for line in lines)
    assert any("last backup job run" in line
               and "failed at stage push" in line for line in lines)
