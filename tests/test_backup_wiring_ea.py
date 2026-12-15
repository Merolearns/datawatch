"""Track EA: backup job template, failure alert, ops run state."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_template_env_names_only_and_cron():
    text = (ROOT / "deploy" / "backup-job.example").read_text()
    for name in ("DATAWATCH_BACKUP_OFFHOST_CMD",
                 "DATAWATCH_BACKUP_PASSPHRASE",
                 "DATAWATCH_BACKUP_STATUS_PATH",
                 "DATAWATCH_BACKUP_ALERT_WEBHOOK_URL"):
        assert name in text
    assert "30 4 * * *" in text
    assert "mode 600" in text


def test_backup_script_status_and_alert_hook():
    text = (ROOT / "deploy" / "backup.sh").read_text()
    assert "trap on_exit EXIT" in text
    assert "write_status failed" in text
    assert "write_status ok" in text
    assert "DATAWATCH_BACKUP_ALERT_WEBHOOK_URL" in text
    assert "last_error_stage" in text
    assert 'exit "$code"' in text
    assert "--proto '=https'" in text
    assert text.index("offhost --snapshot") < text.index("rotate --dir")
    # Alert payload carries no passphrase or snapshot path.
    alert = text.split("alert_failure()")[1].split("}")[0]
    assert "PASSPHRASE" not in alert
    assert "SNAPSHOT" not in alert


def test_runbook_enable_steps():
    text = (ROOT / "docs" / "backup-job.md").read_text()
    assert "Enable steps" in text
    assert "restore drill" in text
    assert "mode 600" in text
    assert "passive" in text


def test_ops_backup_job_run_state(tmp_path, monkeypatch):
    import app as app_module
    import events

    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-value")
    status_path = tmp_path / "backup-status.json"
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_STATUS_PATH", str(status_path))
    app = app_module.create_app(db_path=str(tmp_path / "app.db"))
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    client.post(
        "/register",
        data={"username": "operator",
              "password": "password123"},
        follow_redirects=True)
    events.main([
        "set-admin", "--db", app.config["DB_PATH"],
        "--username", "operator"])
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "Backup job: no run recorded yet" in body
    status_path.write_text(json.dumps({
        "last_run_at": "2026-12-15T04:30:00Z",
        "last_result": "failed",
        "last_error_stage": "offhost",
    }), encoding="utf-8")
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "Backup job: last run 2026-12-15 04:30 UTC" in body
    assert "result failed" in body
    assert "last backup job run" in body
    assert "at stage offhost" in body
    status_path.write_text(json.dumps({
        "last_run_at": "2026-12-15T04:30:00Z",
        "last_result": "ok",
    }), encoding="utf-8")
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "result ok" in body
    assert "at stage" not in body
    assert "last backup job run" in body
    assert "over 36 hours old" in body
