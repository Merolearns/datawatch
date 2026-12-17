"""Track FD pins: account export and deletion in a leaf.

The account export, account deletion, dataset row deletion, and
the export caps moved verbatim from store.py into the leaf module
account_export.py. store re-exports every moved name identically,
constants and the page-size dict included, so callers are
unchanged. account_export is canonical for patching the caps:
export_account reads them there, and webhook log pruning in
store reads the shared keep cap through the leaf.
"""

import sqlite3
from pathlib import Path

import account_export
import export_caps
import store

MOVED_NAMES = [
    "EXPORT_MAX_DATASETS", "EXPORT_MAX_RUNS_PER_DATASET",
    "EXPORT_MAX_VERSIONS_PER_DATASET",
    "EXPORT_MAX_MEASUREMENT_EVENTS", "EXPORT_MAX_RUNS_TOTAL",
    "EXPORT_MAX_VERSIONS_TOTAL", "EXPORT_MAX_ACKS_PER_DATASET",
    "EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET",
    "EXPORT_MAX_AUDIT_EVENTS", "EXPORT_MAX_SUPPORT_MESSAGES",
    "EXPORT_MAX_REFILL_SLOTS_PER_DATASET", "EXPORT_PAGE_SIZES",
    "WEBHOOK_LOG_KEEP_PER_DATASET", "_delete_dataset_rows",
    "_export_page_meta", "export_account", "delete_account",
]

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True},
    ],
}


def _account(tmp_path):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    dataset_id = store.create_dataset(db, user_id, "orders", CONTRACT)
    return db, user_id, dataset_id


def test_moved_names_reexported_identically():
    assert len(MOVED_NAMES) == 17
    for name in MOVED_NAMES:
        assert getattr(store, name) is getattr(
            account_export, name), name
    # Values pinned against the pre-move baseline, not just
    # store-to-leaf identity.
    assert account_export.EXPORT_MAX_DATASETS == 500
    assert account_export.EXPORT_MAX_RUNS_PER_DATASET == 1_000
    assert account_export.EXPORT_MAX_VERSIONS_PER_DATASET == 200
    assert account_export.EXPORT_MAX_MEASUREMENT_EVENTS == 10_000
    assert account_export.EXPORT_MAX_RUNS_TOTAL == 10_000
    assert account_export.EXPORT_MAX_VERSIONS_TOTAL == 2_000
    assert account_export.EXPORT_MAX_ACKS_PER_DATASET == 100
    assert (
        account_export.EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET
        == 500)
    assert account_export.EXPORT_MAX_AUDIT_EVENTS == 1_000
    assert account_export.EXPORT_MAX_SUPPORT_MESSAGES == 500
    assert (
        account_export.EXPORT_MAX_REFILL_SLOTS_PER_DATASET == 500)
    assert account_export.WEBHOOK_LOG_KEEP_PER_DATASET == 50


def test_account_export_is_a_leaf():
    source = Path(account_export.__file__).read_text(
        encoding="utf-8")
    assert "import store" not in source
    assert account_export.EXPORT_PAGE_SIZES[
        "webhook_deliveries"] == (
        account_export.WEBHOOK_LOG_KEEP_PER_DATASET)


def test_export_and_delete_round_trip_through_store(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    exported = store.export_account(db, user_id)
    assert exported["datasets_total"] == 1
    assert exported["datasets"][0]["id"] == dataset_id
    assert store.delete_account(db, user_id) is True
    assert store.export_account(db, user_id) is None
    assert store.delete_account(db, user_id) is False


def test_caps_patch_through_leaf(tmp_path, monkeypatch):
    db, user_id, dataset_id = _account(tmp_path)
    monkeypatch.setattr(export_caps, "EXPORT_MAX_DATASETS", 0)
    exported = store.export_account(db, user_id)
    assert exported["datasets"] == []
    assert exported["datasets_total"] == 1
    assert exported["datasets_truncated"] is True
    monkeypatch.setattr(export_caps, "EXPORT_MAX_DATASETS", 500)
    monkeypatch.setattr(export_caps, "WEBHOOK_LOG_KEEP_PER_DATASET", 2)
    # Rows inserted directly bypass pruning, so the export limit
    # itself must read the patched leaf cap.
    with sqlite3.connect(db) as conn:
        for _ in range(3):
            conn.execute(
                "INSERT INTO webhook_deliveries"
                " (dataset_id, alert_id, is_test, outcome,"
                "  http_status, error_type, attempts, created_at)"
                " VALUES (?, NULL, 0, 'delivered', 200, NULL, 1,"
                "  '2026-01-01T00:00:00+00:00')",
                (dataset_id,))
    exported = store.export_account(db, user_id)
    entry = exported["datasets"][0]
    assert entry["webhook_deliveries_total"] == 3
    assert entry["webhook_deliveries_included"] == 2
    for _ in range(3):
        store.record_webhook_delivery(
            db, dataset_id, None, True, "delivered",
            http_status=200, attempts=1)
    rows = store.list_webhook_deliveries(db, dataset_id, limit=10)
    assert len(rows) == 2
