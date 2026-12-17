"""Track HM pins: export caps and page metadata extracted from
account_export.py into export_caps.py, re-exported identically so
callers are unchanged. export_caps is canonical for patching caps.
"""

import subprocess
import sys

import account_export
import export_caps
import store

MOVED = (
    "WEBHOOK_LOG_KEEP_PER_DATASET",
    "EXPORT_MAX_DATASETS",
    "EXPORT_MAX_RUNS_PER_DATASET",
    "EXPORT_MAX_VERSIONS_PER_DATASET",
    "EXPORT_MAX_MEASUREMENT_EVENTS",
    "EXPORT_MAX_RUNS_TOTAL",
    "EXPORT_MAX_VERSIONS_TOTAL",
    "EXPORT_MAX_ACKS_PER_DATASET",
    "EXPORT_MAX_SNAPSHOT_HISTORY_PER_DATASET",
    "EXPORT_MAX_AUDIT_EVENTS",
    "EXPORT_MAX_SUPPORT_MESSAGES",
    "EXPORT_MAX_REFILL_SLOTS_PER_DATASET",
    "EXPORT_PAGE_SIZES",
    "_export_page_meta",
)


def test_moved_names_are_identical_objects():
    for name in MOVED:
        assert getattr(account_export, name) is getattr(
            export_caps, name)
        assert getattr(store, name) is getattr(export_caps, name)
    assert export_caps.WEBHOOK_LOG_KEEP_PER_DATASET == 50
    assert export_caps.EXPORT_MAX_DATASETS == 500
    assert export_caps.EXPORT_PAGE_SIZES["datasets"] == 500
    assert export_caps.EXPORT_PAGE_SIZES["webhook_deliveries"] == 50


def test_leaf_imports_without_account_export_or_store():
    code = (
        "import sys; import export_caps; "
        "assert 'account_export' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_page_meta_round_trip():
    meta = export_caps._export_page_meta("runs", 2, 10, 2500)
    assert meta == {
        "runs_page": 2,
        "runs_page_size": 1000,
        "runs_has_more": True,
    }
    meta = export_caps._export_page_meta("runs", 3, 500, 2500)
    assert meta["runs_has_more"] is False


def test_cap_patch_through_leaf_bites_export(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    store.init_db(db)
    user_id = store.create_user(db, "owner", "hash")
    contract = {
        "name": "orders",
        "columns": [
            {"name": "order_id", "type": "integer",
             "required": True},
        ],
    }
    store.create_dataset(db, user_id, "one", contract)
    store.create_dataset(db, user_id, "two", contract)
    monkeypatch.setattr(export_caps, "EXPORT_MAX_DATASETS", 1)
    data = store.export_account(db, user_id)
    assert len(data["datasets"]) == 1
    assert data["datasets_total"] == 2
    assert data["datasets_truncated"] is True
