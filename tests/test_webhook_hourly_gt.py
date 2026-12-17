"""Track GT pins: webhook hourly caps live in webhook_hourly."""

import subprocess
import sys

import monitor
import webhook_guards
import webhook_hourly

MOVED = [
    "WEBHOOK_DATASET_HOURLY_CAP",
    "WEBHOOK_GLOBAL_HOURLY_CAP",
    "WEBHOOK_HOST_HOURLY_CAP",
    "_webhook_guard_lock",
    "_webhook_hits",
    "_webhook_global_hits",
    "_webhook_host_hits",
    "_webhook_pending_backfill",
    "_hourly_guard_conn",
    "_hourly_scopes",
    "_hourly_reserve_persisted",
    "_ensure_backfill_meta",
    "last_webhook_backfill",
    "webhook_backfill_history",
]


def test_moved_names_identical():
    for name in MOVED:
        assert getattr(webhook_guards, name) is getattr(
            webhook_hourly, name), name
        assert getattr(monitor, name) is getattr(
            webhook_hourly, name), name
    assert webhook_hourly.WEBHOOK_DATASET_HOURLY_CAP == 120
    assert webhook_hourly.WEBHOOK_GLOBAL_HOURLY_CAP == 600
    assert webhook_hourly.WEBHOOK_HOST_HOURLY_CAP == 120


def test_leaf_imports_without_webhook_guards():
    code = (
        "import sys, webhook_hourly; "
        "assert 'webhook_guards' not in sys.modules; "
        "assert 'monitor' not in sys.modules; "
        "print(webhook_hourly.WEBHOOK_DATASET_HOURLY_CAP)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        check=True,
    )
    assert int(out.stdout.strip()) == 120


def test_hourly_reserve_round_trip(tmp_path):
    db = str(tmp_path / "hourly.db")
    scopes = webhook_hourly._hourly_scopes(7, "hooks.example.com")
    assert [scope for scope, _k, _c, _r in scopes] == [
        "dataset", "host", "global"]
    host_key = scopes[1][1]
    assert len(host_key) == 32
    assert "hooks.example.com" not in host_key
    assert webhook_hourly._hourly_reserve_persisted(
        db, 7, "hooks.example.com") is None
    assert webhook_hourly.last_webhook_backfill(db) is None
    assert webhook_hourly.webhook_backfill_history(db) == []


def test_hourly_cap_refuses_excess(tmp_path, monkeypatch):
    db = str(tmp_path / "capped.db")
    monkeypatch.setattr(
        webhook_hourly, "WEBHOOK_DATASET_HOURLY_CAP", 1)
    assert webhook_hourly._hourly_reserve_persisted(
        db, 9, "hooks.example.com") is None
    assert webhook_hourly._hourly_reserve_persisted(
        db, 9, "hooks.example.com") == "dataset_capped"
    # A different dataset still reserves under the global cap.
    assert webhook_hourly._hourly_reserve_persisted(
        db, 10, "hooks.example.com") is None
