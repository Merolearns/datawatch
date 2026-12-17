"""Track DF: expired overlap purge.

An expired previous signing secret used to sit
encrypted on a dormant dataset until its next
signing access. The scheduler now purges expired
overlaps daily, each audited once, active overlaps
untouched, and the ops page counts active overlaps
beside expired ones awaiting the purge.
"""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import monitor
import store
from app import create_app

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer",
         "required": True, "unique": True},
    ],
}
T0 = datetime(2026, 12, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DATAWATCH_NO_SCHEDULER", "1")
    monkeypatch.setenv("DATAWATCH_SECRET", "test-secret-df")
    yield


@pytest.fixture
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"))
    app.config.update(TESTING=True,
                      WTF_CSRF_ENABLED=False)
    store.init_db(app.config["DB_PATH"])
    return app


@pytest.fixture
def db(app):
    return app.config["DB_PATH"]


@pytest.fixture
def client(app):
    client = app.test_client()
    client.post("/register", data={
        "username": "owner",
        "password": "password123"})
    return client


def _dataset(db, name):
    user = store.get_user(db, "owner")
    return store.create_dataset(
        db, user["id"], name, CONTRACT)


def _overlap(db, dataset_id, overlap_seconds, now=T0):
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_old_" + str(dataset_id),
        now=now)
    store.set_webhook_signing_secret(
        db, dataset_id, "whsec_new_" + str(dataset_id),
        overlap_seconds=overlap_seconds, now=now)


def _row(db, dataset_id):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT previous_secret_enc,"
            " previous_fingerprint, overlap_until"
            " FROM webhook_signing_secrets"
            " WHERE dataset_id = ?",
            (dataset_id,)).fetchone()


def _expired_audits(db):
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE event_type ="
            " 'webhook_signing_overlap_expired'"
        ).fetchone()[0]


def test_purge_expired_only_audited_once(client, db, caplog):
    expired = _dataset(db, "expired")
    active = _dataset(db, "active")
    plain = _dataset(db, "plain")
    _overlap(db, expired, 3600)
    _overlap(db, active, 604800)
    store.set_webhook_signing_secret(
        db, plain, "whsec_plain", now=T0)
    later = T0 + timedelta(seconds=3601)
    with caplog.at_level(logging.INFO, logger="monitor"):
        assert monitor.purge_expired_signing_overlaps(
            db, now=later) == 1
    assert "event=signing_overlap_purge count=1" in \
        caplog.text
    assert _row(db, expired) == (None, None, None)
    assert _row(db, active)[0] is not None
    assert _row(db, active)[2] is not None
    assert _expired_audits(db) == 1
    # A second daily run finds nothing and audits
    # nothing more; the active overlap still signs.
    assert monitor.purge_expired_signing_overlaps(
        db, now=later) == 0
    assert _expired_audits(db) == 1
    assert store.get_webhook_signing_secrets(
        db, active, now=later) == [
            "whsec_new_" + str(active),
            "whsec_old_" + str(active)]
    assert store.get_webhook_signing_secrets(
        db, expired, now=later) == [
            "whsec_new_" + str(expired)]


def test_overlap_counts_and_ops_page(client, db):
    expired = _dataset(db, "expired")
    active = _dataset(db, "active")
    _overlap(db, expired, 3600)
    _overlap(db, active, 604800)
    later = T0 + timedelta(seconds=3601)
    assert store.signing_overlap_counts(
        db, now=later) == {
            "active": 1, "expired_pending": 1}
    with store._connect(db) as conn:
        conn.execute(
            "UPDATE users SET is_admin = 1"
            " WHERE username = 'owner'")
    page = client.get("/admin/ops").get_data(
        as_text=True)
    # The page counts at real now, when both windows
    # from the fixed test time have long ended; the
    # wording and the backup warning are the pin.
    assert "Webhook signing rotation overlaps:" in page
    assert "expired awaiting the daily purge" in page
    assert "Backups taken " \
        "before removal still hold them" in page
    assert "whsec_" not in page
    # After the purge the expired count clears.
    assert store.purge_expired_signing_overlaps(
        db, now=later) == 1
    assert store.signing_overlap_counts(
        db, now=later) == {
            "active": 1, "expired_pending": 0}


def test_counts_and_purge_before_signing_table(client, db):
    with store._connect(db) as conn:
        conn.execute(
            "DROP TABLE webhook_signing_secrets")
    assert store.signing_overlap_counts(db) is None
    assert store.purge_expired_signing_overlaps(db) == 0


def test_scheduler_daily_purge_and_readme_note():
    root = Path(__file__).resolve().parent.parent
    monitor_src = (root / "scheduler.py").read_text()
    daily = monitor_src.split(
        "if last_purge_day[0] != today:")[1].split(
        "# Hourly, not daily")[0]
    assert "purge_expired_signing_overlaps(db_path)" \
        in daily
    assert "signing_overlap_purge_error" in daily
    readme = (root / "README.md").read_text()
    assert "daily\npurge clears it from live records" \
        in readme
    assert "until the backup itself\nrotates out" \
        in readme
    assert "does not make an expired" in readme
    assert "rotate webhook signing secrets after" \
        in readme
