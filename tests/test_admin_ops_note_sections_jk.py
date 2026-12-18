"""Track JK pins: ops note section helpers extracted, note unchanged."""

import subprocess
import sys

import admin_ops_note
import admin_ops_note_sections as sections
from app import create_app

NAMES = (
    "_mail_lines",
    "_backfill_lines",
    "_overlap_lines",
    "_backup_lines",
    "_previous_secret_lines",
)


def test_moved_names_identical():
    for name in NAMES:
        assert getattr(admin_ops_note, name) is getattr(sections, name)


def test_leaf_imports_without_admin_ops_note():
    code = (
        "import sys; import admin_ops_note_sections; "
        "assert 'admin_ops_note' not in sys.modules")
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_mail_and_backup_lines_round_trip(tmp_path, monkeypatch):
    monkeypatch.delenv("DATAWATCH_BACKUP_STATUS_PATH", raising=False)
    app = create_app(str(tmp_path / "jk.db"))
    with app.app_context():
        mail = sections._mail_lines()
        backup = sections._backup_lines()
    assert mail[0].startswith("Mail this process: sent ")
    assert any(line.startswith("Mail sending:") for line in mail)
    assert backup[0].startswith("Backups: last local snapshot ")
    assert any("no encrypted off-host backup" in line
               for line in backup)
    assert any(line.startswith("Backup job:") for line in backup)


def test_backfill_overlap_previous_lines_round_trip(tmp_path):
    db_path = str(tmp_path / "jk.db")
    app = create_app(db_path)
    with app.app_context():
        backfill = sections._backfill_lines(db_path)
        overlap = sections._overlap_lines(db_path)
        previous = sections._previous_secret_lines()
    assert backfill[0].startswith("Webhook hourly-cap backfill:")
    assert overlap[0].startswith(
        "Webhook signing rotation overlaps:")
    assert previous == [
        "Previous secret: not configured "
        "(no rotation window open)"]
