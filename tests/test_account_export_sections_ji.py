"""Track JI pins: account export section helpers in a leaf.

The per-dataset, audit log, support, beta acceptance, and
truncation rollup sections moved verbatim from account_export.py
into account_export_sections.py. account_export re-exports every
moved name identically so callers are unchanged; patch the
helpers in account_export_sections.
"""

import sqlite3
import subprocess
import sys

import account_export
import account_export_sections
import store

MOVED_NAMES = [
    "_export_dataset", "_export_audit_log", "_export_support",
    "_export_beta_acceptances", "_truncation_summary",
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
    assert len(MOVED_NAMES) == 5
    for name in MOVED_NAMES:
        assert getattr(account_export, name) is getattr(
            account_export_sections, name), name
    assert store.export_account is account_export.export_account


def test_leaf_imports_without_account_export_or_store():
    code = (
        "import account_export_sections, sys; "
        "assert 'account_export' not in sys.modules; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_export_round_trip_with_sections(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO webhook_deliveries"
            " (dataset_id, alert_id, is_test, outcome,"
            "  http_status, error_type, attempts, created_at)"
            " VALUES (?, NULL, 0, 'delivered', 200, NULL, 1,"
            "  '2026-01-01T00:00:00+00:00')",
            (dataset_id,))
    exported = store.export_account(db, user_id)
    assert exported["datasets_total"] == 1
    entry = exported["datasets"][0]
    assert entry["id"] == dataset_id
    assert entry["webhook_deliveries_total"] == 1
    assert entry["contract_versions_total"] == 1
    assert exported["audit_log_total"] >= 1
    assert exported["support_messages_total"] == 0
    assert exported["support_replies_total"] == 0
    assert len(exported["beta_acceptances"]) == 1
    assert exported["beta_acceptances_status"] == "recorded"
    # Preserved quirk: the loop reused the dataset_id
    # parameter, so an unscoped export names the last
    # included dataset.
    assert exported["export_dataset_id"] == dataset_id
    scoped = store.export_account(db, user_id, dataset_id=dataset_id)
    assert scoped["export_dataset_id"] == dataset_id
    assert scoped["datasets_total"] == 1
    missing = store.export_account(db, user_id, dataset_id=999999)
    assert missing["datasets"] == []
    assert missing["export_dataset_id"] == 999999


def test_rollup_and_beta_helpers_round_trip(tmp_path):
    db, user_id, dataset_id = _account(tmp_path)
    exported = store.export_account(db, user_id)
    summary = account_export_sections._truncation_summary(
        exported["datasets"], 5, [], 3, [], 0, [], 0, [], 0,
        lambda name: 1, lambda name: 0)
    by_name = {row["list"]: row for row in summary}
    assert by_name["datasets"]["included"] == 1
    assert by_name["datasets"]["total"] == 5
    assert by_name["measurement_events"]["total"] == 3
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        rows, status = (
            account_export_sections._export_beta_acceptances(
                conn, user_id, "owner"))
    assert len(rows) == 1
    assert rows[0]["version"] == 2
    assert status == "recorded"
