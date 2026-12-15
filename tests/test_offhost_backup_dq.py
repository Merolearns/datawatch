"""Track DQ: encrypted off-host backup, manifest, restore drill,
ops backup status with stale warning."""

import importlib.util
import json
import os
import shutil

import pytest

import store

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None,
    reason="openssl not available")


def _load(name):
    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def snapshot(tmp_path):
    path = str(tmp_path / "test.db")
    store.init_db(path)
    user_id = store.create_user(path, "tester", "hash")
    store.create_dataset(path, user_id, "orders", CONTRACT)
    backup = _load("backup_db")
    return backup.take_backup(
        path, str(tmp_path / "backups"), keep=14)


def test_encrypted_push_and_restore_drill(
        snapshot, tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_PASSPHRASE", "test-passphrase-value")
    offhost = _load("offhost_backup")
    dest = str(tmp_path / "offhost")
    manifest = offhost.push_offhost(snapshot, dest)
    name = os.path.basename(snapshot)
    encrypted = os.path.join(dest, name + ".enc")
    manifest_path = os.path.join(dest, name + ".manifest.json")
    assert os.path.isfile(encrypted)
    assert os.path.isfile(manifest_path)
    with open(encrypted, "rb") as handle:
        assert b"SQLite format 3" not in handle.read()
    assert "plaintext_sha256" not in manifest
    assert manifest["plaintext_hmac"] != \
        manifest["ciphertext_sha256"]
    counts = offhost.restore_drill_offhost(
        encrypted, manifest_path)
    assert counts == {"users": 1, "datasets": 1, "runs": 0}
    status = offhost.read_status(os.path.join(
        os.path.dirname(snapshot), "backup-status.json"))
    assert status["last_offhost_name"] == name + ".enc"
    assert status["last_local_at"]
    assert "test-passphrase-value" not in json.dumps(status)
    assert "test-passphrase-value" not in json.dumps(manifest)


def test_push_refuses_without_passphrase_and_dry_run(
        snapshot, tmp_path, monkeypatch, capsys):
    offhost = _load("offhost_backup")
    dest = str(tmp_path / "offhost")
    monkeypatch.delenv(
        "DATAWATCH_BACKUP_PASSPHRASE", raising=False)
    with pytest.raises(ValueError, match="refusing to push"):
        offhost.push_offhost(snapshot, dest)
    assert not os.path.exists(dest)
    assert offhost.push_offhost(
        snapshot, dest, dry_run=True) is None
    assert "dry run" in capsys.readouterr().out
    assert not os.path.exists(dest)


def test_tampered_copy_and_wrong_passphrase_refused(
        snapshot, tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_PASSPHRASE", "right-passphrase")
    offhost = _load("offhost_backup")
    dest = str(tmp_path / "offhost")
    offhost.push_offhost(snapshot, dest)
    name = os.path.basename(snapshot)
    encrypted = os.path.join(dest, name + ".enc")
    manifest_path = os.path.join(dest, name + ".manifest.json")
    with open(encrypted, "ab") as handle:
        handle.write(b"tamper")
    with pytest.raises(ValueError, match="checksum mismatch"):
        offhost.restore_drill_offhost(encrypted, manifest_path)
    offhost.push_offhost(snapshot, dest)
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_PASSPHRASE", "wrong-passphrase")
    with pytest.raises(Exception):
        offhost.restore_drill_offhost(encrypted, manifest_path)


def test_ops_backup_status_and_stale_warning(
        tmp_path, monkeypatch):
    import app as app_module
    import events

    monkeypatch.setenv(
        "DATAWATCH_SECRET", "test-secret-value")
    status_path = tmp_path / "backup-status.json"
    monkeypatch.setenv(
        "DATAWATCH_BACKUP_STATUS_PATH", str(status_path))
    app = app_module.create_app(
        db_path=str(tmp_path / "app.db"))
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
    assert "last encrypted off-host copy not recorded" in body
    assert "no encrypted off-host backup" in body
    assert "docs/offhost-backup.md" in body
    status_path.write_text(json.dumps({
        "last_local_at": "2020-01-01T00:00:00Z",
        "last_offhost_at": "2020-01-01T00:00:00Z",
    }), encoding="utf-8")
    body = client.get("/admin/ops").get_data(as_text=True)
    assert "over 36 hours old" in body
