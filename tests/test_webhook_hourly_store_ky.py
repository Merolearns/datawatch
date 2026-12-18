"""Track KY pins: hourly guard storage lives in
webhook_hourly_store."""

import sqlite3
import subprocess
import sys
import time

import monitor
import webhook_guards
import webhook_hourly
import webhook_hourly_store

MOVED = [
    "_hourly_guard_conn",
    "_ensure_backfill_meta",
    "last_webhook_backfill",
    "webhook_backfill_history",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(webhook_hourly, name) is getattr(
            webhook_hourly_store, name), name
        assert getattr(webhook_guards, name) is getattr(
            webhook_hourly_store, name), name
        assert getattr(monitor, name) is getattr(
            webhook_hourly_store, name), name


def test_leaf_imports_without_resident():
    code = (
        "import sys, webhook_hourly_store; "
        "assert 'webhook_hourly' not in sys.modules; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True,
        text=True, check=True,
    )
    assert out.stdout.strip() == "ok"


def test_backfill_reads_round_trip(tmp_path):
    db = str(tmp_path / "store.db")
    assert webhook_hourly_store.last_webhook_backfill(db) is None
    assert webhook_hourly_store.webhook_backfill_history(db) == []
    # A fallback admission backfilled on recovery is then
    # visible through both reads.
    webhook_hourly._webhook_pending_backfill[db] = [
        (7, "hooks.example.com", time.time())]
    assert webhook_hourly._hourly_reserve_persisted(
        db, 7, "hooks.example.com") is None
    note = webhook_hourly_store.last_webhook_backfill(db)
    assert note[0] == 1 and note[3] == 1 and note[4] == 1
    history = webhook_hourly_store.webhook_backfill_history(db)
    assert len(history) == 1 and history[0][0] == 1


def test_leaf_patch_bites_reserve_and_reads(tmp_path, monkeypatch):
    db = str(tmp_path / "down.db")

    def down(_db_path):
        raise sqlite3.OperationalError("database down")

    monkeypatch.setattr(
        webhook_hourly_store, "_hourly_guard_conn", down)
    assert webhook_hourly._hourly_reserve_persisted(
        db, 7, "hooks.example.com") is False
    assert webhook_hourly_store.last_webhook_backfill(db) is None
    assert webhook_hourly_store.webhook_backfill_history(db) == []
